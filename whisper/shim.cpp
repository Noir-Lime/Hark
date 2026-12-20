// shim.cpp - the whole C ABI between Hark (hark.py, which loads this library with ctypes) and whisper.cpp.
//
//   void *hark_whisper_init(const char *model_path, int use_gpu);     // NULL on failure
//   int   hark_whisper_transcribe(void *ctx, const float *samples, int n_samples,
//                                 const char *language, const char *prompt, int beam_size,
//                                 char *out, int out_cap);            // bytes written, or < 0
//   void  hark_whisper_free(void *ctx);
//   const char *hark_whisper_system_info(void);
//   void  hark_warm(void *ctx);                                       // either engine: one pass on silence
//
// Audio is 16 kHz mono float32 in [-1, 1]. Text is UTF-8, NUL-terminated.
//
// Every whisper_full_params decision is made here, so the Python side never touches a
// whisper struct. What a call does:
//
//   1. Digital silence (peak below -80 dBFS) returns "" without running anything.
//   2. A Silero voice-activity model (embedded in the dylib, runs on the CPU, about 2 ms
//      per second of audio) marks where speech is. No speech at all: return "".
//      Without this step whisper answers silence and noise with invented text
//      ("Thank you.", ".", or a repetition of the prompt).
//   3. whisper transcribes the buffer up to 0.3 s after the last speech; the pause before
//      the key was released is left out, because in recordings longer than 30 s such a
//      tail can end up alone in a window and gets invented text too. For the same reason
//      segments that lie entirely in a stretch without speech are dropped. The rest is
//      joined and trimmed. Nothing is ever cut at the start or in the middle.
//   4. Text without a single letter or digit (a lone "." for example) becomes "".
//
// Quitting: the host may simply call exit(). Contexts that were not freed are released
// by an atexit handler (see "process exit" below); without it ggml abort()s on exit.
//
// Environment (read once per process / per init):
//   HARK_WHISPER_DEBUG=1    whisper.cpp, ggml and this shim log to stderr (silent otherwise);
//                           timings and sizes only, never the words: stderr ends up in Hark's log
//   HARK_WHISPER_NO_VAD=1   no voice-activity model: skips step 2 and the segment check of step 3
//   HARK_WHISPER_THREADS=n  CPU threads for whisper (default: number of fast cores, max 8)
//
// The second engine, Parakeet (TDT transducer, from the same whisper.cpp checkout):
//
//   void *hark_parakeet_init(const char *model_path, int use_gpu);     // NULL on failure
//   int   hark_parakeet_transcribe(void *ctx, const float *samples, int n_samples,
//                                  char *out, int out_cap);            // bytes written, or < 0
//   void  hark_parakeet_free(void *ctx);
//
// Same audio, same text, same return codes, same steps 1, 2 and 4 and the same environment.
// It has no language, prompt or beam parameter: the model picks the language itself and
// parakeet.cpp only decodes greedily. Step 3 is one encoder pass over the speech (no
// 30 s windows, so there are no segments to check): from 0.3 s before the first speech to
// 0.3 s after the last, followed by half a second of silence.

#include "whisper.h"
#include "parakeet.h"

#include <CoreFoundation/CoreFoundation.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include <sys/sysctl.h>

#define HARK_EXPORT extern "C" __attribute__((visibility("default")))

// Return codes of hark_whisper_transcribe. A value >= 0 is the number of bytes written
// to out, not counting the terminating NUL; 0 means "nothing was said".
enum {
    HARK_ERR_ARGS      = -1, // ctx/out is NULL, out_cap <= 0, n_samples < 0, samples is NULL, or a sample is NaN/inf
    HARK_ERR_LANGUAGE  = -2, // language is not a code whisper knows
    HARK_ERR_WHISPER   = -3, // whisper_full() failed (run with HARK_WHISPER_DEBUG=1 to see why), or the process is exiting
    HARK_ERR_TRUNCATED = -4, // out was too small; out holds the text cut at a character boundary
    HARK_ERR_EXCEPTION = -5, // a C++ exception was caught (out of memory, ...)
};

// The Silero VAD model (ggml format), placed into the dylib by build.sh with .incbin.
extern "C" const unsigned char hark_vad_model_start[];
extern "C" const unsigned char hark_vad_model_end[];

namespace {

const int   kSampleRate   = 16000;
const float kSilencePeak  = 1e-4f; // -80 dBFS, about 3 steps of 16-bit audio
const int   kVadFrame     = 512;   // samples per Silero frame at 16 kHz (32 ms)
const float kVadThreshold = 0.35f; // speech probability that counts as speech; measured: noise,
                                   // key clicks and tones stay below 0.12, speech reaches 0.66-1.0
                                   // even at -60 dB gain, at -5 dB SNR or when whispered; hum with
                                   // harmonics and low thumps reach 0.36-0.64, mostly for 2-3 frames
const int   kVadMinFrames = 4;     // at least 128 ms of speech frames, else "no speech"
const int   kVadSlack     = kSampleRate / 5; // 0.2 s tolerance on whisper's segment timestamps
const float kVadTailThreshold = 0.15f;       // the tail is cut 0.3 s after the last frame that reaches
const int   kVadTailMargin    = kSampleRate * 3 / 10; // this. Words some 25 dB below the speech before
                                                      // them score like noise (0.00-0.16) and are cut too.
const int   kWindow       = 30 * kSampleRate; // whisper works on 30 s windows
const int   kParakeetTail = kSampleRate / 2;  // digital silence appended for parakeet (see there)

struct hark_ctx {
    whisper_context *     wctx = nullptr;
    parakeet_context *    pctx = nullptr; // set instead of wctx by hark_parakeet_init
    whisper_vad_context * vad  = nullptr; // nullptr: no VAD step
    std::vector<char>     speech;         // per VAD frame of the current buffer: 1 = speech; empty = unknown
    int                   n_threads = 4;
    std::mutex            mutex; // a whisper_context must not be used from two threads at once
};

// ---------------------------------------------------------------------------------
// logging
// ---------------------------------------------------------------------------------

bool g_debug = false;

bool env_flag(const char * name) {
    const char * v = getenv(name);
    return v != nullptr && v[0] != '\0' && strcmp(v, "0") != 0;
}

void log_nothing(ggml_log_level, const char *, void *) {}

void log_to_stderr(ggml_log_level, const char * text, void *) {
    fputs(text, stderr);
    fflush(stderr);
}

// Installed before the first call into whisper/ggml, because the very first call
// already initializes the Metal backend, which logs.
void install_logging() {
    static std::once_flag once;
    std::call_once(once, [] {
        g_debug = env_flag("HARK_WHISPER_DEBUG");
        whisper_log_set(g_debug ? log_to_stderr : log_nothing, nullptr);
        parakeet_log_set(g_debug ? log_to_stderr : log_nothing, nullptr);
    });
}

double ms_since(std::chrono::steady_clock::time_point t0) {
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
}

// ---------------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------------

// Threads for the CPU side of the work (mel spectrogram, token sampling, and the whole
// model when Metal is not available): the fast cores, at most 8. With the GPU doing the
// heavy lifting anything from 1 to 12 threads measured within 20 ms of each other.
int default_threads() {
    if (const char * v = getenv("HARK_WHISPER_THREADS")) {
        const int n = atoi(v);
        if (n >= 1 && n <= 64) return n;
    }
    int n = 0;
    size_t size = sizeof(n);
    if (sysctlbyname("hw.perflevel0.physicalcpu", &n, &size, nullptr, 0) != 0 || n <= 0) {
        n = 4;
    }
    return std::max(1, std::min(n, 8));
}

bool is_space(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f';
}

std::string trimmed(const std::string & s) {
    size_t b = 0, e = s.size();
    while (b < e && is_space((unsigned char) s[b])) b++;
    while (e > b && is_space((unsigned char) s[e - 1])) e--;
    return s.substr(b, e - b);
}

// Largest n <= max_bytes such that s[0..n) does not end in the middle of a UTF-8 sequence.
size_t utf8_prefix(const std::string & s, size_t max_bytes) {
    if (s.size() <= max_bytes) return s.size();
    size_t n = max_bytes;
    while (n > 0 && ((unsigned char) s[n] & 0xC0) == 0x80) n--;
    return n;
}

// True if the text contains a letter or digit of any script (Unicode categories L, M, N).
bool has_letter_or_digit(const std::string & s) {
    CFStringRef str = CFStringCreateWithBytes(kCFAllocatorDefault, (const UInt8 *) s.data(),
                                              (CFIndex) s.size(), kCFStringEncodingUTF8, false);
    if (str == nullptr) {
        return true; // not valid UTF-8: hand it over as it is rather than guess
    }
    const bool found = CFStringFindCharacterFromSet(
        str, CFCharacterSetGetPredefined(kCFCharacterSetAlphaNumeric),
        CFRangeMake(0, CFStringGetLength(str)), 0, nullptr);
    CFRelease(str);
    return found;
}

// ---------------------------------------------------------------------------------
// voice activity detection
// ---------------------------------------------------------------------------------

struct mem_reader {
    const unsigned char * pos;
    const unsigned char * end;
};

whisper_vad_context * load_embedded_vad() {
    mem_reader reader = { hark_vad_model_start, hark_vad_model_end };

    whisper_model_loader loader = {};
    loader.context = &reader;
    loader.read = [](void * c, void * output, size_t size) -> size_t {
        mem_reader * r = static_cast<mem_reader *>(c);
        const size_t n = std::min(size, (size_t) (r->end - r->pos));
        memcpy(output, r->pos, n);
        r->pos += n;
        return n;
    };
    loader.eof = [](void * c) -> bool {
        mem_reader * r = static_cast<mem_reader *>(c);
        return r->pos >= r->end;
    };
    loader.close = [](void *) {};

    whisper_vad_context_params vparams = whisper_vad_default_context_params();
    vparams.n_threads = 1;     // the model is tiny: 1 thread measured faster than 2 or 4
    vparams.use_gpu   = false;
    return whisper_vad_init_with_params(&loader, vparams);
}

// Runs the VAD over the buffer and fills ctx->speech. Returns false if the buffer holds
// no speech. On true, n_keep is the number of samples to transcribe (the rest is the
// pause after the last speech) and n_lead, if asked for, the number of samples that lie
// more than 0.3 s before the first speech. If the VAD itself fails, ctx->speech stays
// empty ("unknown"), n_keep is everything, n_lead nothing and the result is true, so a
// VAD problem can never swallow speech.
bool find_speech(hark_ctx * ctx, const float * samples, int n_samples, int & n_keep, int * n_lead = nullptr) {
    ctx->speech.clear();
    n_keep = n_samples;
    if (n_lead != nullptr) *n_lead = 0;

    const auto t0 = std::chrono::steady_clock::now();

    if (!whisper_vad_detect_speech(ctx->vad, samples, n_samples)) {
        return true;
    }
    const int     n_frames = whisper_vad_n_probs(ctx->vad);
    const float * probs    = whisper_vad_probs(ctx->vad);
    if (probs == nullptr || n_frames != (n_samples + kVadFrame - 1) / kVadFrame) {
        return true; // not the frame size this code was written for
    }

    int   n_speech = 0, first = -1, last = -1;
    float p_max    = 0.0f;
    ctx->speech.resize((size_t) n_frames);
    for (int i = 0; i < n_frames; i++) {
        ctx->speech[(size_t) i] = probs[i] >= kVadThreshold;
        n_speech += ctx->speech[(size_t) i];
        if (probs[i] >= kVadTailThreshold) {
            if (first < 0) first = i;
            last = i;
        }
        p_max = std::max(p_max, probs[i]);
    }
    const bool found = n_speech >= kVadMinFrames;
    if (found) {
        const int64_t speech_end = (int64_t) (last + 1) * kVadFrame;
        int64_t keep = speech_end + kVadTailMargin;
        if (speech_end <= kWindow) {
            keep = std::min<int64_t>(keep, kWindow); // speech that fits into one window stays in one window
        }
        n_keep = (int) std::min<int64_t>(keep, n_samples);
        if (n_lead != nullptr) {
            *n_lead = (int) std::max<int64_t>(0, (int64_t) first * kVadFrame - kVadTailMargin); // samples before speech begins
        }
    }

    if (g_debug) {
        fprintf(stderr, "hark: vad: %d of %d frames are speech (p_max %.3f), transcribing %.2f of %.2f s, %.1f ms\n",
                n_speech, n_frames, p_max, (double) n_keep / kSampleRate, (double) n_samples / kSampleRate, ms_since(t0));
    }
    return found;
}

// Did the VAD see speech between t0 and t1 (whisper segment times, in 10 ms units)?
bool speech_between(const hark_ctx * ctx, int64_t t0, int64_t t1) {
    if (ctx->speech.empty() || t1 < t0) {
        return true; // unknown: keep the segment
    }
    const int64_t n     = (int64_t) ctx->speech.size();
    const int64_t first = std::max<int64_t>(0, (t0 * (kSampleRate / 100) - kVadSlack) / kVadFrame);
    const int64_t last  = std::min<int64_t>(n - 1, (t1 * (kSampleRate / 100) + kVadSlack) / kVadFrame);
    if (first > last) {
        return true; // timestamps outside the buffer: keep the segment
    }
    for (int64_t i = first; i <= last; i++) {
        if (ctx->speech[(size_t) i]) return true;
    }
    return false;
}

// ---------------------------------------------------------------------------------
// process exit
// ---------------------------------------------------------------------------------
//
// ggml's Metal backend keeps its device in a static object whose destructor asserts
// that every GPU buffer has been released ("most likely you haven't deallocated all
// Metal resources before exiting") and abort()s otherwise. A host that calls exit()
// while a model is loaded would therefore crash on quit and leave a crash report.
// So the live contexts are tracked here, and an atexit handler releases what is left.
// The handler is registered after ggml's statics exist, hence it runs before their
// destructors.

struct live_contexts {
    std::mutex              mutex;
    std::vector<hark_ctx *> items;
};

live_contexts & live() {
    static live_contexts * set = new live_contexts(); // never destroyed: used during exit
    return *set;
}

// Frees the whisper side of a context; the hark_ctx itself and its mutex stay valid.
void release(hark_ctx * ctx) {
    std::lock_guard<std::mutex> lock(ctx->mutex); // waits for a running transcription
    if (ctx->vad != nullptr) {
        whisper_vad_free(ctx->vad);
        ctx->vad = nullptr;
    }
    if (ctx->wctx != nullptr) {
        whisper_free(ctx->wctx);
        ctx->wctx = nullptr;
    }
    if (ctx->pctx != nullptr) {
        parakeet_free(ctx->pctx);
        ctx->pctx = nullptr;
    }
}

void release_all_at_exit() {
    std::lock_guard<std::mutex> lock(live().mutex);
    for (hark_ctx * ctx : live().items) {
        release(ctx); // not deleted: another thread may still be about to lock its mutex
    }
    live().items.clear();
}

void track(hark_ctx * ctx) {
    static std::once_flag once;
    std::call_once(once, [] {
        ggml_backend_dev_count(); // make sure ggml's device statics exist before our handler
        atexit(release_all_at_exit);
    });
    std::lock_guard<std::mutex> lock(live().mutex);
    live().items.push_back(ctx);
}

void untrack(hark_ctx * ctx) {
    std::lock_guard<std::mutex> lock(live().mutex);
    auto & items = live().items;
    items.erase(std::remove(items.begin(), items.end(), ctx), items.end());
}

// ---------------------------------------------------------------------------------
// warm-up
// ---------------------------------------------------------------------------------
//
// The first pass through a model compiles its Metal pipelines: measured 50-230 ms extra
// for whisper and 150-350 ms for parakeet. That is paid here, at load time, on one
// second of silence whose result is thrown away, so the first dictation is as fast as
// the second. (hark_*_transcribe never reaches the model for silence, so the host
// cannot do this itself.)
void warm_up(hark_ctx * ctx) {
    const std::vector<float> quiet((size_t) kSampleRate, 0.0f);
    const auto t0 = std::chrono::steady_clock::now();
    if (ctx->wctx != nullptr) {
        whisper_full_params p = whisper_full_default_params(WHISPER_SAMPLING_BEAM_SEARCH);
        p.n_threads        = ctx->n_threads;
        p.language         = "en";
        p.no_context       = true;
        p.print_special    = false;
        p.print_progress   = false;
        p.print_realtime   = false;
        p.print_timestamps = false;
        p.temperature_inc  = 0.0f; // one pass: whatever whisper invents for silence is good enough here
        whisper_full(ctx->wctx, p, quiet.data(), (int) quiet.size());
    }
    if (ctx->pctx != nullptr) {
        parakeet_full_params p = parakeet_full_default_params(PARAKEET_SAMPLING_GREEDY);
        p.n_threads  = ctx->n_threads;
        p.no_context = true;
        parakeet_full(ctx->pctx, p, quiet.data(), (int) quiet.size());
    }
    if (g_debug) {
        fprintf(stderr, "hark: warm-up pass: %.1f ms\n", ms_since(t0));
    }
}

} // namespace

// ---------------------------------------------------------------------------------
// C ABI
// ---------------------------------------------------------------------------------

HARK_EXPORT void * hark_whisper_init(const char * model_path, int use_gpu) {
    if (model_path == nullptr || model_path[0] == '\0') {
        return nullptr;
    }
    install_logging();

    try {
        whisper_context_params cparams = whisper_context_default_params();
        cparams.use_gpu    = use_gpu != 0; // Metal; whisper.cpp falls back to the CPU if it cannot be set up
        cparams.flash_attn = true;         // whisper.cpp default; off measured 25% slower in the encoder
        cparams.gpu_device = 0;

        whisper_context * wctx = whisper_init_from_file_with_params(model_path, cparams);
        if (wctx == nullptr) {
            return nullptr;
        }

        hark_ctx * ctx = new hark_ctx();
        ctx->wctx      = wctx;
        ctx->n_threads = default_threads();

        if (!env_flag("HARK_WHISPER_NO_VAD")) {
            const auto t0 = std::chrono::steady_clock::now();
            ctx->vad = load_embedded_vad(); // nullptr on failure: transcription works without it
            if (g_debug) {
                fprintf(stderr, "hark: vad: embedded model (%ld bytes) %s, %.1f ms\n",
                        (long) (hark_vad_model_end - hark_vad_model_start),
                        ctx->vad != nullptr ? "loaded" : "FAILED to load", ms_since(t0));
            }
        }
        if (g_debug) {
            fprintf(stderr, "hark: init done: n_threads = %d, use_gpu = %d, vad = %s\n",
                    ctx->n_threads, use_gpu != 0, ctx->vad != nullptr ? "on" : "off");
        }
        track(ctx);
        warm_up(ctx);
        return ctx;
    } catch (...) {
        return nullptr;
    }
}

HARK_EXPORT int hark_whisper_transcribe(void * vctx, const float * samples, int n_samples,
                                        const char * language, const char * prompt, int beam_size,
                                        char * out, int out_cap) {
    if (out != nullptr && out_cap > 0) {
        out[0] = '\0'; // on every error path the caller finds an empty string
    }
    if (vctx == nullptr || out == nullptr || out_cap <= 0 || n_samples < 0 ||
        (n_samples > 0 && samples == nullptr)) {
        return HARK_ERR_ARGS;
    }
    if (n_samples == 0) {
        return 0;
    }

    hark_ctx * ctx = static_cast<hark_ctx *>(vctx);

    try {
        std::lock_guard<std::mutex> lock(ctx->mutex);
        if (ctx->wctx == nullptr) {
            return HARK_ERR_WHISPER; // the process is exiting, the model is gone
        }

        const bool auto_lang = language == nullptr || language[0] == '\0' || strcmp(language, "auto") == 0;
        if (!auto_lang && whisper_lang_id(language) < 0) {
            return HARK_ERR_LANGUAGE;
        }

        // 1. reject broken input, skip digital silence
        float peak = 0.0f;
        for (int i = 0; i < n_samples; i++) {
            const float v = std::fabs(samples[i]);
            if (!std::isfinite(v)) {
                return HARK_ERR_ARGS;
            }
            peak = std::max(peak, v);
        }
        if (peak < kSilencePeak) {
            if (g_debug) fprintf(stderr, "hark: peak %.6f: digital silence, nothing to do\n", peak);
            return 0;
        }

        // 2. is there speech, and where
        int n_keep = n_samples;
        ctx->speech.clear();
        if (ctx->vad != nullptr && !find_speech(ctx, samples, n_samples, n_keep)) {
            return 0;
        }

        // 3. transcribe
        const bool beam = beam_size > 1;
        whisper_full_params p = whisper_full_default_params(beam ? WHISPER_SAMPLING_BEAM_SEARCH
                                                                 : WHISPER_SAMPLING_GREEDY);

        p.n_threads = ctx->n_threads;

        // what to do
        p.translate       = false;                        // transcribe in the spoken language
        p.language        = auto_lang ? "auto" : language; // "auto" costs one more encoder pass
        p.detect_language = false;

        // context
        p.no_context           = true;  // never condition on the text of an earlier call
        p.initial_prompt       = (prompt != nullptr && prompt[0] != '\0') ? prompt : nullptr;
        p.carry_initial_prompt = true;  // the vocabulary hint applies to every 30 s window

        // segmentation: timestamps stay on. They are what moves the 30 s window; without
        // them whisper jumps a full 30 s and drops the words that straddle the boundary.
        p.no_timestamps    = false;
        p.single_segment   = false;
        p.token_timestamps = false;
        p.max_len          = 0;
        p.max_tokens       = 0;
        p.audio_ctx        = 0;     // full encoder context: smaller is 2-4x faster on short
                                    // clips but now and then repeats a sentence many times

        // output: nothing is printed by whisper.cpp itself
        p.print_special    = false;
        p.print_progress   = false;
        p.print_realtime   = false;
        p.print_timestamps = false;

        // decoding. The temperature fallback (temperature_inc 0.2, entropy/logprob
        // thresholds) stays at the whisper.cpp defaults: it costs nothing on normal speech
        // and is what stops repetition loops.
        p.suppress_blank = true;
        p.suppress_nst   = true;    // no "[MUSIC]", "(laughs)", musical notes, ...
        p.temperature    = 0.0f;
        if (beam) {
            p.beam_search.beam_size = std::min(beam_size, 8); // WHISPER_MAX_DECODERS
        }

        const auto t0 = std::chrono::steady_clock::now();
        if (whisper_full(ctx->wctx, p, samples, n_keep) != 0) {
            return HARK_ERR_WHISPER;
        }

        std::string text;
        const int n_segments = whisper_full_n_segments(ctx->wctx);
        for (int i = 0; i < n_segments; i++) {
            const char * seg = whisper_full_get_segment_text(ctx->wctx, i);
            if (seg == nullptr) {
                continue;
            }
            const int64_t seg_t0 = whisper_full_get_segment_t0(ctx->wctx, i);
            const int64_t seg_t1 = whisper_full_get_segment_t1(ctx->wctx, i);
            const bool keep = speech_between(ctx, seg_t0, seg_t1);
            if (g_debug) {
                fprintf(stderr, "hark: segment %d [%.2f-%.2f s] %s: %zu bytes\n", i, seg_t0 / 100.0, seg_t1 / 100.0,
                        keep ? "kept" : "DROPPED, no speech there", strlen(seg));
            }
            if (!keep) {
                continue;
            }
            text += seg;
        }
        text = trimmed(text);
        if (g_debug) {
            fprintf(stderr, "hark: whisper: %d segments, %zu bytes, %.1f ms\n", n_segments, text.size(), ms_since(t0));
        }

        // 4. punctuation alone is not a transcript
        if (!text.empty() && !has_letter_or_digit(text)) {
            if (g_debug) fprintf(stderr, "hark: dropping %zu bytes: no letter or digit\n", text.size());
            return 0;
        }

        const size_t cap = (size_t) out_cap - 1;
        const size_t n   = utf8_prefix(text, cap);
        memcpy(out, text.data(), n);
        out[n] = '\0';

        return n < text.size() ? HARK_ERR_TRUNCATED : (int) n;
    } catch (...) {
        out[0] = '\0';
        return HARK_ERR_EXCEPTION;
    }
}

HARK_EXPORT void hark_whisper_free(void * vctx) {
    if (vctx == nullptr) {
        return;
    }
    hark_ctx * ctx = static_cast<hark_ctx *>(vctx);
    try {
        untrack(ctx);
        release(ctx);
        delete ctx;
    } catch (...) {
    }
}

// ---------------------------------------------------------------------------------
// C ABI: Parakeet
// ---------------------------------------------------------------------------------

HARK_EXPORT void * hark_parakeet_init(const char * model_path, int use_gpu) {
    if (model_path == nullptr || model_path[0] == '\0') {
        return nullptr;
    }
    install_logging();

    try {
        parakeet_context_params cparams = parakeet_context_default_params();
        cparams.use_gpu    = use_gpu != 0; // Metal; parakeet.cpp uses the CPU if it finds no GPU device
        cparams.gpu_device = 0;

        parakeet_context * pctx = parakeet_init_from_file_with_params(model_path, cparams);
        if (pctx == nullptr) {
            return nullptr;
        }

        hark_ctx * ctx = new hark_ctx();
        ctx->pctx      = pctx;
        ctx->n_threads = default_threads();
        if (!env_flag("HARK_WHISPER_NO_VAD")) {
            ctx->vad = load_embedded_vad(); // nullptr on failure: transcription works without it
        }
        if (g_debug) {
            fprintf(stderr, "hark: parakeet init done: n_threads = %d, use_gpu = %d, vad = %s\n",
                    ctx->n_threads, use_gpu != 0, ctx->vad != nullptr ? "on" : "off");
        }
        track(ctx);
        warm_up(ctx);
        return ctx;
    } catch (...) {
        return nullptr;
    }
}

HARK_EXPORT int hark_parakeet_transcribe(void * vctx, const float * samples, int n_samples,
                                         char * out, int out_cap) {
    if (out != nullptr && out_cap > 0) {
        out[0] = '\0'; // on every error path the caller finds an empty string
    }
    if (vctx == nullptr || out == nullptr || out_cap <= 0 || n_samples < 0 ||
        (n_samples > 0 && samples == nullptr)) {
        return HARK_ERR_ARGS;
    }
    if (n_samples == 0) {
        return 0;
    }

    hark_ctx * ctx = static_cast<hark_ctx *>(vctx);

    try {
        std::lock_guard<std::mutex> lock(ctx->mutex);
        if (ctx->pctx == nullptr) {
            return HARK_ERR_WHISPER; // the process is exiting, or this is not a parakeet context
        }

        // 1. reject broken input, skip digital silence. Also skip anything under two mel
        // frames (20 ms): parakeet.cpp normalises the spectrogram with a variance over
        // (frames - 1) and would divide by zero.
        float peak = 0.0f;
        for (int i = 0; i < n_samples; i++) {
            const float v = std::fabs(samples[i]);
            if (!std::isfinite(v)) {
                return HARK_ERR_ARGS;
            }
            peak = std::max(peak, v);
        }
        if (peak < kSilencePeak || n_samples < 2 * PARAKEET_HOP_LENGTH) {
            return 0;
        }

        // 2. is there speech, and where. Parakeet invents less than whisper, but it does
        // answer a short noise with "Yeah." or "Okay." now and then.
        int n_keep = n_samples, n_lead = 0;
        ctx->speech.clear();
        if (ctx->vad != nullptr && !find_speech(ctx, samples, n_samples, n_keep, &n_lead)) {
            return 0;
        }

        // Parakeet hears best when the buffer is speech from the first sample and ends in
        // silence. Measured on 64 one- and two-word phrases: as recorded 3-4 were wrong
        // (other alphabets, invented endings); with half a second of digital silence after
        // the speech 1-2; with the noise before the first word left out as well 0-2. More
        // silence at the end, or any at the start, did not help.
        std::vector<float> audio;
        audio.reserve((size_t) (n_keep - n_lead) + (size_t) kParakeetTail);
        audio.assign(samples + n_lead, samples + n_keep);
        audio.resize(audio.size() + (size_t) kParakeetTail, 0.0f);

        // 3. transcribe
        parakeet_full_params p = parakeet_full_default_params(PARAKEET_SAMPLING_GREEDY); // the only strategy
        p.n_threads  = ctx->n_threads;
        p.no_context = true; // never continue the decoder state of an earlier call

        const auto t0 = std::chrono::steady_clock::now();
        if (parakeet_full(ctx->pctx, p, audio.data(), (int) audio.size()) != 0) {
            return HARK_ERR_WHISPER;
        }

        std::string text;
        const int n_segments = parakeet_full_n_segments(ctx->pctx);
        for (int i = 0; i < n_segments; i++) {
            const char * seg = parakeet_full_get_segment_text(ctx->pctx, i);
            if (seg != nullptr) {
                text += seg;
            }
        }
        text = trimmed(text);
        if (g_debug) {
            fprintf(stderr, "hark: parakeet: %d segments, %zu bytes, %.1f ms\n", n_segments, text.size(), ms_since(t0));
        }

        // 4. punctuation alone is not a transcript
        if (!text.empty() && !has_letter_or_digit(text)) {
            if (g_debug) fprintf(stderr, "hark: dropping %zu bytes: no letter or digit\n", text.size());
            return 0;
        }

        const size_t cap = (size_t) out_cap - 1;
        const size_t n   = utf8_prefix(text, cap);
        memcpy(out, text.data(), n);
        out[n] = '\0';

        return n < text.size() ? HARK_ERR_TRUNCATED : (int) n;
    } catch (...) {
        out[0] = '\0';
        return HARK_ERR_EXCEPTION;
    }
}

HARK_EXPORT void hark_parakeet_free(void * vctx) {
    if (vctx == nullptr) {
        return;
    }
    hark_ctx * ctx = static_cast<hark_ctx *>(vctx);
    try {
        untrack(ctx);
        release(ctx);
        delete ctx;
    } catch (...) {
    }
}

// Runs the model of either kind of context once on a second of silence. A host that has
// been idle calls this when the hotkey goes down: the OS compresses or swaps out what a
// waiting process holds, and ggml lets the GPU buffers go three minutes after their last
// use. The pass brings all of it back while the user is still speaking.
HARK_EXPORT void hark_warm(void * vctx) {
    if (vctx == nullptr) {
        return;
    }
    hark_ctx * ctx = static_cast<hark_ctx *>(vctx);
    try {
        std::lock_guard<std::mutex> lock(ctx->mutex);
        warm_up(ctx);
    } catch (...) {
    }
}

HARK_EXPORT const char * hark_whisper_system_info(void) {
    static std::once_flag once;
    static std::string    info; // built once, so the returned pointer stays valid

    install_logging();

    std::call_once(once, [] {
        try {
            std::string s = "whisper.cpp ";
            s += whisper_version();
            s += " | n_threads = " + std::to_string(default_threads());
            s += env_flag("HARK_WHISPER_NO_VAD") ? " | vad = off" : " | vad = silero (embedded)";

            // the devices ggml registered in this process; whisper uses the first GPU one
            s += " | devices:";
            for (size_t i = 0; i < ggml_backend_dev_count(); i++) {
                ggml_backend_dev_t dev = ggml_backend_dev_get(i);
                const char * type = "?";
                switch (ggml_backend_dev_type(dev)) {
                    case GGML_BACKEND_DEVICE_TYPE_CPU:   type = "cpu";   break;
                    case GGML_BACKEND_DEVICE_TYPE_GPU:   type = "gpu";   break;
                    case GGML_BACKEND_DEVICE_TYPE_IGPU:  type = "igpu";  break;
                    case GGML_BACKEND_DEVICE_TYPE_ACCEL: type = "accel"; break;
                    default: break;
                }
                s += " ";
                s += ggml_backend_dev_name(dev);
                s += " [";
                s += type;
                s += "] ";
                s += ggml_backend_dev_description(dev);
                s += ";";
            }

            s += " | ";
            s += whisper_print_system_info();

            info = s;
        } catch (...) {
            info.clear();
        }
    });
    return info.c_str();
}
