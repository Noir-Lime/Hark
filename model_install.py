"""Install Hark's clean-up model: Nanbeige4.3-3B with its authors' own 4-bit weights, as a folder MLX loads.

    python model_install.py DEST [--keep]

What it does: downloads the pinned files from huggingface.co with curl (4.0 GB of weights from
Nanbeige/Nanbeige4.3-3B-INT4, 21 MB of tokenizer files from Nanbeige/Nanbeige4.3-3B; both apache-2.0), checks
every byte against the SHA-256 recorded here, and rewrites the weights into MLX's layout. Nothing is
re-quantised: the authors' integers are taken over unchanged; only the embedding and the output head, which
they ship in full precision, are stored at 8 bits. The result (3.2 GB) is checked against the SHA-256 of the
build that Hark was tested with. No Python from either repository is fetched or run.

The downloads sit in DEST.download while the work is going on and are deleted afterwards (--keep leaves them).
"""
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

WEIGHTS = ("Nanbeige/Nanbeige4.3-3B-INT4", "d2c7a54be718722cdf961401321c10e4df7423c7", {
    "config.json": (4419, "85b18684a2a7e75ec7dd73a35c3040a42eeda7ebd8c6691d3c7f904e3c288669"),
    "model.safetensors": (4003437976, "fb8b019348f7cbe870ecb8fe2753d5c9a1fc6b8bb672c85e1c26e818be34a538"),
})
TOKENIZER = ("Nanbeige/Nanbeige4.3-3B", "2840e39d4ab71e0b7fc34c9ee2b3acfcae134a12", {
    "generation_config.json": (187, "68c690ce23efb6caae30c006ff3c1efd826297ff1df4338c04f7ac6f685d8746"),
    "added_tokens.json": (174, "9e3b127a27647df2c353cc1e5500826f7cdbe8bd15a458e368bba8422e9719cf"),
    "special_tokens_map.json": (623, "b718fce2b7a8940ffeddc1e67f3b092cc0d13ac885c63a021528786f8c4cf6c0"),
    "tokenizer_config.json": (11033, "91f4aec9f1fafb9924659bc3d843130bd3b092418327f31a998156aa07aa44b7"),
    "tokenizer.json": (18450979, "1d858a0fc007f22af6ae18bfa1ae52d30e398aa9cd1ea06e7777176869346a3f"),
    "tokenizer.model": (2782298, "fb41d04798b714520a9b075727b0226538b7330254299062742c50ec8374bc36"),
})
BUILT = {  # what the conversion must produce, byte for byte (mlx 0.32.4)
    "model.safetensors": (3183959376, "87b29881edfa53a1ea931cf6e61eaacc8d082a18e60aa628368314be1252df59"),
    "config.json": (10790, "0dca5e1a4b829409416cdf1dbd9dde98a49bf43d0f77de64d32f3ae2d631ff41"),
}
HEAD_BITS = 8


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while chunk := file.read(1 << 22):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(source, name, folder, say):
    """One pinned file into folder, resumable; anything but the pinned bytes is deleted and reported."""
    repository, revision, files = source
    size, wanted = files[name]
    done, part = folder / name, folder / (name + ".part")
    if done.exists():
        if done.stat().st_size == size and sha256(done) == wanted:
            return
        done.unlink()
    if part.exists() and part.stat().st_size > size:
        part.unlink()
    if not part.exists() or part.stat().st_size < size:
        say(f"downloading {name} ({size / 1e6:,.0f} MB)" + (" — resuming" if part.exists() else ""))
        url = f"https://huggingface.co/{repository}/resolve/{revision}/{name}"
        progress = ["--progress-bar"] if sys.stderr.isatty() else ["--silent", "--show-error"]
        code = subprocess.run(["/usr/bin/curl", "--fail", "--location", "--continue-at", "-", "--retry", "5", "--retry-delay", "3",
                               "--connect-timeout", "30", *progress, "--output", str(part), url]).returncode
        if code:
            raise SystemExit(f"download of {name} failed (curl exit {code}); run the command again to resume")
    if part.stat().st_size != size:
        got = part.stat().st_size
        part.unlink()
        raise SystemExit(f"{name}: got {got} bytes, expected {size} (is a proxy or sign-in page answering?); run the command again")
    if sha256(part) != wanted:
        part.unlink()
        raise SystemExit(f"{name}: SHA-256 mismatch; the download was deleted")
    part.rename(done)


def convert(source, fresh):
    """The authors' file (compressed-tensors "pack-quantized") as MLX affine-quantised weights.

    Theirs:  w[i, j] = (q[i, j] - zero_point[i, g]) * scale[i, g],  g = j // group; q stored as
    u = q + 2**(bits-1), 32/bits values per 32-bit word, first value in the lowest bits.
    MLX's:   w = scales * u + biases, u packed the same way.
    So the words are taken over as they are, scales = scale, biases = -scale * (2**(bits-1) + zero_point)."""
    import mlx.core as mx
    import numpy as np

    u = mx.array(np.arange(64, dtype=np.uint32).reshape(2, 32) % 16)    # MLX's bit order, on a toy tensor
    packed = mx.sum(u.reshape(2, 4, 8) << (mx.arange(8, dtype=mx.uint32) * 4), axis=-1)
    scale, bias = mx.array([[0.5], [0.25]]), mx.array([[-1.0], [2.0]])
    if not mx.allclose(mx.dequantize(packed, scale, bias, group_size=32, bits=4), u.astype(mx.float32) * scale + bias).item():
        raise SystemExit("this MLX packs quantised weights differently from the one Hark was written for; nothing was installed")

    config = json.loads((source / "config.json").read_text())
    theirs = config.pop("quantization_config")
    if theirs.get("quant_method") != "compressed-tensors" or theirs.get("format") != "pack-quantized":
        raise SystemExit("the weights are not in the format this installer converts; nothing was installed")
    for key in ("auto_map", "model_file"):      # names of Python files to run: never fetched, never mentioned
        config.pop(key, None)
    tensors = mx.load(str(source / "model.safetensors"))
    out, quantization = {}, {"group_size": 32, "bits": 4, "mode": "affine"}
    for name in sorted(tensors):
        if name.endswith((".weight_scale", ".weight_zero_point", ".weight_shape")):
            continue
        if not name.endswith(".weight_packed"):
            out[name] = tensors[name]            # norms, embedding, head
            continue
        base = name[: -len(".weight_packed")]
        packed, scale = tensors[name], tensors[base + ".weight_scale"]
        rows, cols = (int(v) for v in tensors[base + ".weight_shape"].tolist())
        bits = packed.shape[1] * 32 // cols
        group = cols // scale.shape[1]
        if packed.shape != (rows, cols * bits // 32) or scale.shape != (rows, cols // group) or (bits, group) not in ((4, 32), (8, 128)):
            raise SystemExit(f"{base}: unexpected layout {packed.shape} / {scale.shape}; nothing was installed")
        offset = 1 << (bits - 1)
        if base + ".weight_zero_point" in tensors:
            per = 32 // bits
            shifts = (mx.arange(per, dtype=mx.int32) * bits)[None, :, None]
            zero_point = ((tensors[base + ".weight_zero_point"][:, None, :] >> shifts) & ((1 << bits) - 1)).reshape(rows, cols // group) - offset
        else:
            zero_point = mx.zeros((rows, cols // group), dtype=mx.int32)
        bias = -(scale.astype(mx.float32) * (offset + zero_point).astype(mx.float32))
        out[base + ".weight"] = packed.view(mx.uint32)
        out[base + ".scales"] = scale
        out[base + ".biases"] = bias.astype(scale.dtype)
        if (bits, group) != (4, 32):
            quantization[base] = {"group_size": group, "bits": bits, "mode": "affine"}
    mx.eval(out)
    for base in ("model.embed_tokens", "lm_head"):   # full precision in the source: 8 bits here
        weight, scales, biases = mx.quantize(out.pop(base + ".weight"), group_size=64, bits=HEAD_BITS)
        out[base + ".weight"], out[base + ".scales"], out[base + ".biases"] = weight, scales, biases
        quantization[base] = {"group_size": 64, "bits": HEAD_BITS, "mode": "affine"}
    mx.eval(out)
    config["quantization"] = quantization
    config["quantization_config"] = quantization
    (fresh / "config.json").write_text(json.dumps(dict(sorted(config.items())), indent=4))
    mx.save_safetensors(str(fresh / "model.safetensors"), out, metadata={"format": "mlx"})


def install(dest, keep=False, say=print):
    dest = Path(dest)
    stage, fresh = dest.with_name(dest.name + ".download"), dest.with_name(dest.name + ".new")
    stage.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    for source in (TOKENIZER, WEIGHTS):
        folder = stage / source[0].split("/")[1]
        folder.mkdir(exist_ok=True)
        for name in source[2]:
            fetch(source, name, folder, say)
    say(f"all files verified ({time.monotonic() - start:.0f} s)")
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    start = time.monotonic()
    convert(stage / WEIGHTS[0].split("/")[1], fresh)
    for name, (size, wanted) in BUILT.items():
        if (fresh / name).stat().st_size != size or sha256(fresh / name) != wanted:
            shutil.rmtree(fresh)
            raise SystemExit(f"the converted {name} is not the file Hark was tested with (another MLX version?); nothing was installed")
    for name in TOKENIZER[2]:
        shutil.copy2(stage / TOKENIZER[0].split("/")[1] / name, fresh / name)
    (fresh / "README.md").write_text(
        f"Nanbeige4.3-3B (apache-2.0): the authors' quantisation-aware-trained 4-bit weights, {WEIGHTS[0]} at revision\n"
        f"{WEIGHTS[1]}, rewritten into MLX's layout by Hark's setup without re-quantising (embedding and\n"
        f"output head stored at {HEAD_BITS} bits); tokenizer files from {TOKENIZER[0]} at revision {TOKENIZER[1]}.\n"
        "model_type \"nanbeige\" needs Hark's nanbeige.py.\n")
    say(f"converted in {time.monotonic() - start:.0f} s: {BUILT['model.safetensors'][0] / 1e9:.2f} GB, identical to the tested build")
    if dest.exists():
        shutil.rmtree(dest)
    fresh.rename(dest)
    if not keep:
        shutil.rmtree(stage)
    say(f"clean-up model ready: {dest}")


if __name__ == "__main__":
    arguments = [a for a in sys.argv[1:] if a != "--keep"]
    if len(arguments) != 1:
        raise SystemExit(__doc__)
    install(arguments[0], keep="--keep" in sys.argv[1:])
