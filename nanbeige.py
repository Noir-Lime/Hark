"""nanbeige.py -- MLX model definition for model_type "nanbeige" (Nanbeige4.2 / Nanbeige4.3, a looped transformer).

mlx-lm 0.31.3 has no mlx_lm/models/nanbeige.py; this file is that module. It is not installed into
site-packages: cleanlm.py (register) puts it in as sys.modules["mlx_lm.models.nanbeige"] before mlx-lm resolves the type.

The forward pass, as read from the authors' reference (modeling_nanbeige.py of Nanbeige/Nanbeige4.3-3B at
revision 2840e39d4ab71e0b7fc34c9ee2b3acfcae134a12, SHA-256 81fb8a49...; read, never imported):

    h = embed_tokens(tokens)
    for loop in range(num_loops):                 # num_loops = 2: the SAME layers, run again
        for i, layer in enumerate(layers):        # 22 pre-norm blocks, weights shared between the loops
            h = h + attention(input_layernorm(h))          # key/value cache index: loop * len(layers) + i
            h = h + mlp(post_attention_layernorm(h))
        h = norm(h)                               # the one final RMSNorm closes EVERY loop
    logits = lm_head(h)                           # (skip_loop_final_norm=True would apply norm once, at the end)

  attention: q_proj hidden -> heads*head_dim (3072 -> 48*128 = 6144: head_dim is NOT hidden/heads),
             k_proj / v_proj hidden -> kv_heads*head_dim (8*128), o_proj heads*head_dim -> hidden, no biases;
             rotary embedding over head_dim with base rope_theta (rotate-half layout), positions 0,1,2,...
             identical in both loops; grouped-query: query head h reads key/value head h // 6; scale
             head_dim ** -0.5; causal.
  mlp:       down_proj(silu(gate_proj(x)) * up_proj(x))
  norm:      x * rsqrt(mean(x^2) + eps) * weight
  head:      lm_head is a separate matrix (tie_word_embeddings = false).

Because every layer runs once per loop over different hidden states, incremental decoding needs one
key/value cache per (loop, layer): make_cache() returns num_loops * len(layers) entries as a flat list,
index loop * len(layers) + layer -- the reference's cache_layer_idx.

Provenance: written here against mlx-lm 0.31.3's own building blocks (the structure of the block classes
follows mlx_lm/models/llama.py, MIT, Apple); the loop, the per-loop cache and the norm placement come from the
reference above. Compared afterwards with upstream mlx-lm's nanbeige.py (pull request ml-explore/mlx-lm #1597).
Portions Copyright © 2023-2024 Apple Inc. (mlx-lm, MIT licence): the notice is in THIRD-PARTY-NOTICES.md.
Nothing here touches the network, the file system, the environment or subprocesses.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

import mlx.core as mx
import mlx.nn as nn

from mlx_lm.models.activations import swiglu
from mlx_lm.models.base import (
    BaseModelArgs,
    create_attention_mask,
    scaled_dot_product_attention,
)
from mlx_lm.models.cache import KVCache
from mlx_lm.models.rope_utils import initialize_rope


@dataclass
class ModelArgs(BaseModelArgs):
    model_type: str
    hidden_size: int
    num_hidden_layers: int
    intermediate_size: int
    num_attention_heads: int
    rms_norm_eps: float
    vocab_size: int
    head_dim: Optional[int] = None
    num_key_value_heads: Optional[int] = None
    max_position_embeddings: Optional[int] = None
    attention_bias: bool = False
    hidden_act: str = "silu"
    rope_theta: float = 10000.0
    rope_scaling: Optional[Dict[str, Union[float, str]]] = None
    tie_word_embeddings: bool = False
    num_loops: int = 1
    loop_loss_weights: Optional[List[float]] = None
    skip_loop_final_norm: bool = False
    # Loop variants that the Nanbeige4.3 reference does not have but that upstream mlx-lm guards against
    # (they have no weights of their own, so a checkpoint using one would load and compute something else):
    enable_double_loop_split: bool = False
    loop_share_kv: bool = False
    enable_depth_attention: bool = False

    def __post_init__(self):
        if self.enable_double_loop_split or self.loop_share_kv or self.enable_depth_attention:
            raise NotImplementedError(
                "enable_double_loop_split, loop_share_kv and enable_depth_attention are not implemented"
            )
        if self.num_key_value_heads is None:
            self.num_key_value_heads = self.num_attention_heads
        if self.head_dim is None:
            self.head_dim = self.hidden_size // self.num_attention_heads
        # reference: _get_num_loops() -- a non-empty loop_loss_weights list wins over num_loops
        if self.loop_loss_weights:
            self.num_loops = len(self.loop_loss_weights) + 1
        if self.num_loops < 1:
            raise ValueError(f"num_loops must be at least 1, got {self.num_loops}")
        if self.num_attention_heads % self.num_key_value_heads:
            raise ValueError("num_attention_heads must be a multiple of num_key_value_heads")
        if self.hidden_act != "silu":
            raise ValueError(f"hidden_act {self.hidden_act!r} is not implemented (only silu)")
        if self.rope_scaling is not None:
            # the reference knows "linear" and "dynamic"; no published checkpoint uses either, and a
            # silently different position encoding would be worse than a refusal
            raise ValueError("rope_scaling is not implemented for model_type nanbeige")


class Attention(nn.Module):
    def __init__(self, args: ModelArgs):
        super().__init__()
        dim = args.hidden_size
        self.n_heads = n_heads = args.num_attention_heads
        self.n_kv_heads = n_kv_heads = args.num_key_value_heads
        self.head_dim = head_dim = args.head_dim
        self.scale = head_dim**-0.5

        self.q_proj = nn.Linear(dim, n_heads * head_dim, bias=args.attention_bias)
        self.k_proj = nn.Linear(dim, n_kv_heads * head_dim, bias=args.attention_bias)
        self.v_proj = nn.Linear(dim, n_kv_heads * head_dim, bias=args.attention_bias)
        self.o_proj = nn.Linear(n_heads * head_dim, dim, bias=args.attention_bias)

        self.rope = initialize_rope(
            head_dim,
            args.rope_theta,
            False,  # rotate-half layout, as in the reference's apply_rotary_pos_emb
            None,
            args.max_position_embeddings,
        )

    def __call__(
        self,
        x: mx.array,
        mask: Optional[mx.array] = None,
        cache: Optional[Any] = None,
    ) -> mx.array:
        B, L, _ = x.shape

        queries, keys, values = self.q_proj(x), self.k_proj(x), self.v_proj(x)
        queries = queries.reshape(B, L, self.n_heads, -1).transpose(0, 2, 1, 3)
        keys = keys.reshape(B, L, self.n_kv_heads, -1).transpose(0, 2, 1, 3)
        values = values.reshape(B, L, self.n_kv_heads, -1).transpose(0, 2, 1, 3)

        if cache is not None:
            queries = self.rope(queries, offset=cache.offset)
            keys = self.rope(keys, offset=cache.offset)
            keys, values = cache.update_and_fetch(keys, values)
        else:
            queries = self.rope(queries)
            keys = self.rope(keys)

        output = scaled_dot_product_attention(
            queries, keys, values, cache=cache, scale=self.scale, mask=mask
        )
        output = output.transpose(0, 2, 1, 3).reshape(B, L, -1)
        return self.o_proj(output)


class MLP(nn.Module):
    def __init__(self, args: ModelArgs):
        super().__init__()
        dim = args.hidden_size
        hidden_dim = args.intermediate_size
        self.gate_proj = nn.Linear(dim, hidden_dim, bias=False)
        self.down_proj = nn.Linear(hidden_dim, dim, bias=False)
        self.up_proj = nn.Linear(dim, hidden_dim, bias=False)

    def __call__(self, x) -> mx.array:
        return self.down_proj(swiglu(self.gate_proj(x), self.up_proj(x)))


class TransformerBlock(nn.Module):
    def __init__(self, args: ModelArgs):
        super().__init__()
        self.self_attn = Attention(args)
        self.mlp = MLP(args)
        self.input_layernorm = nn.RMSNorm(args.hidden_size, eps=args.rms_norm_eps)
        self.post_attention_layernorm = nn.RMSNorm(
            args.hidden_size, eps=args.rms_norm_eps
        )

    def __call__(
        self,
        x: mx.array,
        mask: Optional[mx.array] = None,
        cache: Optional[Any] = None,
    ) -> mx.array:
        h = x + self.self_attn(self.input_layernorm(x), mask, cache)
        return h + self.mlp(self.post_attention_layernorm(h))


class NanbeigeModel(nn.Module):
    def __init__(self, args: ModelArgs):
        super().__init__()
        self.args = args
        self.vocab_size = args.vocab_size
        self.num_loops = args.num_loops
        self.skip_loop_final_norm = args.skip_loop_final_norm
        assert self.vocab_size > 0
        self.embed_tokens = nn.Embedding(args.vocab_size, args.hidden_size)
        self.layers = [TransformerBlock(args) for _ in range(args.num_hidden_layers)]
        self.norm = nn.RMSNorm(args.hidden_size, eps=args.rms_norm_eps)

    def __call__(
        self,
        inputs: mx.array,
        cache=None,
        input_embeddings: Optional[mx.array] = None,
    ):
        if input_embeddings is not None:
            h = input_embeddings
        else:
            h = self.embed_tokens(inputs)

        n = len(self.layers)
        if cache is None:
            cache = [None] * (self.num_loops * n)
        elif len(cache) != self.num_loops * n:
            raise ValueError(
                f"nanbeige needs {self.num_loops * n} cache entries "
                f"({self.num_loops} loops x {n} layers; use model.make_cache()), got {len(cache)}"
            )

        # every (loop, layer) cache holds the same number of positions, so one mask serves all of them
        mask = create_attention_mask(h, cache[0])

        for loop in range(self.num_loops):
            base = loop * n
            for i, layer in enumerate(self.layers):
                h = layer(h, mask, cache[base + i])
            if not self.skip_loop_final_norm:
                h = self.norm(h)

        if self.skip_loop_final_norm:
            h = self.norm(h)
        return h


class Model(nn.Module):
    def __init__(self, args: ModelArgs):
        super().__init__()
        self.args = args
        self.model_type = args.model_type
        self.model = NanbeigeModel(args)
        if not args.tie_word_embeddings:
            self.lm_head = nn.Linear(args.hidden_size, args.vocab_size, bias=False)

    def __call__(
        self,
        inputs: mx.array,
        cache=None,
        input_embeddings: Optional[mx.array] = None,
    ):
        out = self.model(inputs, cache, input_embeddings)
        if self.args.tie_word_embeddings:
            return self.model.embed_tokens.as_linear(out)
        return self.lm_head(out)

    def sanitize(self, weights):
        # the reference registers rotary inv_freq as a non-persistent buffer; drop it if a file has it
        weights = {k: v for k, v in weights.items() if "rotary_emb.inv_freq" not in k}
        if self.args.tie_word_embeddings:
            weights.pop("lm_head.weight", None)
        return weights

    @property
    def layers(self):
        """The physical layers (22 for Nanbeige4.3-3B); each is run num_loops times."""
        return self.model.layers

    @property
    def num_loops(self):
        return self.model.num_loops

    def make_cache(self):
        """One KVCache per (loop, layer), flat: index = loop * len(layers) + layer."""
        return [KVCache() for _ in range(self.model.num_loops * len(self.model.layers))]
