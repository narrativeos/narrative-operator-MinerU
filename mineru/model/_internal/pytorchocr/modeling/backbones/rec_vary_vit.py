# Copyright (c) 2020 PaddlePaddle Authors. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""PP-FormulaNet_plus-L 的视觉骨干：Vary_VIT_B_Formula 的 torch 移植。

结构移植自 PaddleOCR ``ppocr/modeling/backbones/rec_vary_vit.py``，但**子模块命名
按官方 ``PP-FormulaNet_plus-L_safetensors`` 导出对齐**（``patch_embed.projection``、
``layers``、``layer_norm1/2``、``multi_modal_projector.{conv1,conv2,linear_1,linear_2}``），
使 ``model.encoder.*`` 权重可直接映射到 ``backbone.*``，不需要逐层重命名。

与 paddle 版的两处显式差异：

- 导出权重带 ``linear_2``（1024→512），骨干直接输出 512 维；head 以
  ``encoder_hidden_size=512`` 消费，不再需要 ``enc_to_dec_proj`` 投影。
- ``pos_embed`` 是权重文件里的固定参数（48x48 网格），不零初始化后训练。
"""

from __future__ import annotations

from typing import Any

import torch
import torch.nn as nn
import torch.nn.functional as F

from .rec_donut_swin import DonutSwinModelOutput

__all__ = ["Vary_VIT_B_Formula"]

_VARY_WINDOW_SIZE = 14


class _MLPBlock(nn.Module):
    """lin1 → 激活 → lin2 的标准 MLP。"""

    def __init__(self, embedding_dim: int, mlp_dim: int) -> None:
        super().__init__()
        self.lin1 = nn.Linear(embedding_dim, mlp_dim)
        self.lin2 = nn.Linear(mlp_dim, embedding_dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.lin2(F.gelu(self.lin1(x)))


class _LayerNorm2d(nn.Module):
    """对通道维做 LayerNorm（逐空间位置），与 paddle 版算子一致。"""

    def __init__(self, num_channels: int, epsilon: float = 1e-6) -> None:
        super().__init__()
        self.weight = nn.Parameter(torch.ones(num_channels))
        self.bias = nn.Parameter(torch.zeros(num_channels))
        self.epsilon = epsilon

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        u = x.mean(1, keepdim=True)
        s = (x - u).pow(2).mean(1, keepdim=True)
        x = (x - u) / torch.sqrt(s + self.epsilon)
        return self.weight[:, None, None] * x + self.bias[:, None, None]


class _PatchEmbed(nn.Module):
    def __init__(self, in_chans: int = 3, embed_dim: int = 768, patch_size: int = 16) -> None:
        super().__init__()
        # 官方导出命名 projection；paddle 源码叫 proj。
        self.projection = nn.Conv2d(in_chans, embed_dim, kernel_size=patch_size, stride=patch_size)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.projection(x)
        # paddle 参考是 transpose([0, 2, 3, 1])；注意 transpose(1, 3) 只交换 1/3 轴，
        # 在 H==W 时会把空间轴静默转置。
        return x.permute(0, 2, 3, 1)  # B C H W -> B H W C


def _window_partition(x: torch.Tensor, window_size: int) -> tuple[torch.Tensor, tuple[int, int]]:
    """B H W C 分窗（带 padding），与 paddle 版语义一致。"""
    _, height, width, channels = x.shape
    pad_height = (window_size - height % window_size) % window_size
    pad_width = (window_size - width % window_size) % window_size
    if pad_height or pad_width:
        x = F.pad(x, (0, 0, 0, pad_width, 0, pad_height))
    padded_height, padded_width = height + pad_height, width + pad_width
    x = x.reshape(
        -1,
        padded_height // window_size,
        window_size,
        padded_width // window_size,
        window_size,
        channels,
    )
    windows = x.permute(0, 1, 3, 2, 4, 5).reshape(
        -1, window_size, window_size, channels
    )
    return windows, (padded_height, padded_width)


def _window_unpartition(
    windows: torch.Tensor,
    window_size: int,
    pad_height_width: tuple[int, int],
    height_width: tuple[int, int],
) -> torch.Tensor:
    padded_height, padded_width = pad_height_width
    height, width = height_width
    batch = windows.shape[0] // (
        (padded_height * padded_width) // (window_size * window_size)
    )
    x = windows.reshape(
        batch,
        padded_height // window_size,
        padded_width // window_size,
        window_size,
        window_size,
        -1,
    )
    x = x.permute(0, 1, 3, 2, 4, 5).reshape(batch, padded_height, padded_width, -1)
    if padded_height > height or padded_width > width:
        x = x[:, :height, :width, :].contiguous()
    return x


def _get_rel_pos(q_size: int, k_size: int, rel_pos: torch.Tensor) -> torch.Tensor:
    """按 q/k 尺寸取（必要时插值）相对位置嵌入。"""
    max_rel_dist = int(2 * max(q_size, k_size) - 1)
    if rel_pos.shape[0] != max_rel_dist:
        rel_pos_resized = F.interpolate(
            rel_pos.reshape(1, rel_pos.shape[0], -1).transpose(0, 2, 1),
            size=max_rel_dist,
            mode="linear",
        )
        rel_pos_resized = rel_pos_resized.reshape(-1, max_rel_dist).transpose(1, 0)
    else:
        rel_pos_resized = rel_pos

    q_coords = torch.arange(q_size, device=rel_pos.device)[:, None] * max(k_size / q_size, 1.0)
    k_coords = torch.arange(k_size, device=rel_pos.device)[None, :] * max(q_size / k_size, 1.0)
    relative_coords = (q_coords - k_coords) + (k_size - 1) * max(q_size / k_size, 1.0)
    return rel_pos_resized[relative_coords.to(torch.long)]


def _add_decomposed_rel_pos(
    attn: torch.Tensor,
    query: torch.Tensor,
    rel_pos_h: torch.Tensor,
    rel_pos_w: torch.Tensor,
    q_size: tuple[int, int],
    k_size: tuple[int, int],
) -> torch.Tensor:
    """MViTv2 式可分解相对位置偏置。"""
    q_h, q_w = q_size
    k_h, k_w = k_size
    relative_h = _get_rel_pos(q_h, k_h, rel_pos_h)
    relative_w = _get_rel_pos(q_w, k_w, rel_pos_w)

    r_q = query.reshape(-1, q_h, q_w, query.shape[-1])
    relative_height = torch.einsum("bhwc,hkc->bhwk", r_q, relative_h)
    relative_width = torch.einsum("bhwc,wkc->bhwk", r_q, relative_w)
    return (
        attn.reshape(-1, q_h, q_w, k_h, k_w)
        + relative_height[:, :, :, :, None]
        + relative_width[:, :, :, None, :]
    ).reshape(attn.shape[0], q_h * q_w, k_h * k_w)


class _Attention(nn.Module):
    """带窗口注意力与相对位置偏置的 QKV 合并注意力。"""

    def __init__(
        self,
        dim: int,
        num_heads: int = 12,
        qkv_bias: bool = True,
        use_rel_pos: bool = True,
        input_size: tuple[int, int] | None = None,
    ) -> None:
        super().__init__()
        self.num_heads = num_heads
        head_dim = dim // num_heads
        self.scale = head_dim**-0.5
        self.qkv = nn.Linear(dim, dim * 3, bias=qkv_bias)
        self.proj = nn.Linear(dim, dim)
        self.use_rel_pos = use_rel_pos
        if self.use_rel_pos:
            assert input_size is not None
            self.rel_pos_h = nn.Parameter(torch.zeros(2 * input_size[0] - 1, head_dim))
            self.rel_pos_w = nn.Parameter(torch.zeros(2 * input_size[1] - 1, head_dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        batch, height, width, _ = x.shape
        qkv = (
            self.qkv(x)
            .reshape(batch, height * width, 3, self.num_heads, -1)
            .permute(2, 0, 3, 1, 4)
            .reshape(3, batch * self.num_heads, height * width, -1)
        )
        query, key, value = qkv[0], qkv[1], qkv[2]
        attn = (query * self.scale) @ key.transpose(-2, -1)
        if self.use_rel_pos:
            attn = _add_decomposed_rel_pos(
                attn, query, self.rel_pos_h, self.rel_pos_w, (height, width), (height, width)
            )
        attn = F.softmax(attn, dim=-1)
        x = (
            (attn @ value)
            .reshape(batch, self.num_heads, height, width, -1)
            .permute(0, 2, 3, 1, 4)
            .reshape(batch, height, width, -1)
        )
        return self.proj(x)


class _Block(nn.Module):
    """ViT block：LN1 → attn → 残差 → LN2 → MLP → 残差。"""

    def __init__(
        self,
        dim: int,
        num_heads: int,
        mlp_ratio: float,
        use_rel_pos: bool,
        window_size: int,
        input_size: tuple[int, int],
    ) -> None:
        super().__init__()
        # 官方导出命名 layer_norm1/2；paddle 源码叫 norm1/2。
        self.layer_norm1 = nn.LayerNorm(dim)
        attn_input_size = input_size if window_size == 0 else (window_size, window_size)
        self.attn = _Attention(
            dim,
            num_heads=num_heads,
            qkv_bias=True,
            use_rel_pos=use_rel_pos,
            input_size=attn_input_size,
        )
        self.layer_norm2 = nn.LayerNorm(dim)
        self.mlp = _MLPBlock(dim, int(dim * mlp_ratio))
        self.window_size = window_size

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        shortcut = x
        x = self.layer_norm1(x)
        padded_height_width: tuple[int, int] | None = None
        if self.window_size > 0:
            height, width = x.shape[1], x.shape[2]
            x, padded_height_width = _window_partition(x, self.window_size)
        x = self.attn(x)
        if self.window_size > 0 and padded_height_width is not None:
            x = _window_unpartition(x, self.window_size, padded_height_width, (height, width))
        x = shortcut + x
        return x + self.mlp(self.layer_norm2(x))


class _Neck2d(nn.Module):
    """1x1 降维 → LN → 3x3 → LN 的卷积颈。"""

    def __init__(self, embed_dim: int, out_chans: int) -> None:
        super().__init__()
        self.conv1 = nn.Conv2d(embed_dim, out_chans, kernel_size=1, bias=False)
        self.layer_norm1 = _LayerNorm2d(out_chans)
        self.conv2 = nn.Conv2d(out_chans, out_chans, kernel_size=3, padding=1, bias=False)
        self.layer_norm2 = _LayerNorm2d(out_chans)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.layer_norm2(self.conv2(self.layer_norm1(self.conv1(x))))


class _MultiModalProjector(nn.Module):
    """neck 特征到解码器宽度的多级投影。

    conv1/conv2 是 paddle 版 net_2/net_3 的 stride-2 卷积（官方导出命名）；
    linear_1 对应 paddle 的 mm_projector_vary；linear_2 是导出新增的 1024→512，
    使骨干直接输出解码器 512 维。
    """

    def __init__(self) -> None:
        super().__init__()
        self.conv1 = nn.Conv2d(256, 512, kernel_size=3, stride=2, padding=1, bias=False)
        self.conv2 = nn.Conv2d(512, 1024, kernel_size=3, stride=2, padding=1, bias=False)
        self.linear_1 = nn.Linear(1024, 1024)
        self.linear_2 = nn.Linear(1024, 512)

    def project(self, x: torch.Tensor) -> torch.Tensor:
        """B C H W 特征 → 展平 → 两级线性投影；输入是 conv2 之后的 1024 通道。"""
        return self.linear_2(self.linear_1(x.flatten(2).transpose(1, 2)))


class Vary_VIT_B_Formula(nn.Module):
    """PP-FormulaNet_plus-L 视觉骨干：768 输入、窗口+全局注意力 ViT、512 输出。"""

    def __init__(
        self,
        in_channels: int = 3,
        image_size: int = 768,
        encoder_embed_dim: int = 768,
        encoder_depth: int = 12,
        encoder_num_heads: int = 12,
        encoder_global_attn_indexes: tuple[int, ...] | list[int] = (2, 5, 8, 11),
    ) -> None:
        super().__init__()
        self.in_channels = in_channels
        self.out_channels = 512
        patch_size = 16
        grid = image_size // patch_size
        self.patch_embed = _PatchEmbed(in_channels, encoder_embed_dim, patch_size)
        # 权重文件自带固定位置嵌入；注册为普通参数以便 strict 加载与 meta 初始化。
        self.pos_embed = nn.Parameter(torch.zeros(1, grid, grid, encoder_embed_dim), requires_grad=False)
        self.layers = nn.ModuleList()
        for index in range(encoder_depth):
            window_size = 0 if index in encoder_global_attn_indexes else _VARY_WINDOW_SIZE
            self.layers.append(
                _Block(
                    dim=encoder_embed_dim,
                    num_heads=encoder_num_heads,
                    mlp_ratio=4.0,
                    use_rel_pos=True,
                    window_size=window_size,
                    input_size=(grid, grid),
                )
            )
        self.neck = _Neck2d(encoder_embed_dim, 256)
        self.multi_modal_projector = _MultiModalProjector()

    def forward(self, input_data: Any) -> Any:
        if self.training:
            pixel_values, label, attention_mask = input_data
        else:
            if isinstance(input_data, list):
                pixel_values = input_data[0]
            else:
                pixel_values = input_data
        if pixel_values.shape[1] == 1:
            pixel_values = torch.repeat_interleave(pixel_values, repeats=3, dim=1)

        x = self.patch_embed(pixel_values) + self.pos_embed
        for layer in self.layers:
            x = layer(x)
        x = self.neck(x.permute(0, 3, 1, 2))  # B H W C -> B C H W
        x = self.multi_modal_projector.conv2(self.multi_modal_projector.conv1(x))
        feature = self.multi_modal_projector.project(x)  # B, N, 512
        donut_swin_output = DonutSwinModelOutput(
            last_hidden_state=feature,
            pooler_output=None,
            hidden_states=None,
            attentions=None,
            reshaped_hidden_states=None,
        )
        if self.training:
            return donut_swin_output, label, attention_mask
        return donut_swin_output
