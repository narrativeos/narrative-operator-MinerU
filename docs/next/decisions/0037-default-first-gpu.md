# ADR-0037: 本地服务默认只使用第一张可见设备

- 状态: Accepted
- 日期: 2026-11-05

## 背景

一台机器上常常同时跑多个服务。此前只有根启动器（`setup.sh` / `setup.ps1` →
`mineru.kit.launch`）会把子进程的 `CUDA_VISIBLE_DEVICES` 钉成 `0`；直接运行
`mineru-kit vlm-server`、`mineru-kit router` 或内联 VLM 时不做限制：

- vLLM / LMDeploy 会为**所有**可见设备做显存画像。已有实验里，父进程同时看到两张卡时，
  自动显存画像会给出偏高的占用估计，引擎以 `No available memory for the cache blocks`
  起不来。
- `mineru-kit router` 的 `--local-gpus auto` 按可见设备**逐卡**起本地 worker，默认就会
  在第二张卡上开一个 worker。

小模型路径本来就用 `get_device()` 返回的 `"cuda"`（即第一张卡），于是「默认用哪张卡」在
不同入口上不一致。

## 决策

- 默认只用第一张可见设备，由 `mineru.model.runtime.device.prefer_first_cuda_device()`
  统一实现：`CUDA_VISIBLE_DEVICES` 未设置（包括空串以外的任何值）时写入 `0`；已设置时
  原样返回，不覆盖调用方的选择。
- 调用点集中在会加载推理引擎的入口，并且必须早于 vLLM / LMDeploy 的 import：
  - `mineru.kit.commands.vlm_server`：本机引擎分支。
  - `mineru.model.vlm.runtime`：内联引擎（`mineru` CLI、api-server 内联 VLM）。
  - `mineru.kit.router.cli`：仅在 `--local-gpus auto` 时调用，使默认不在多余的卡上起
    worker；显式 CSV 与已设置的可见设备不受影响。
- 根启动器继续拥有「用户显式选择」这一层：`--gpu`（默认 `DEFAULT_GPU = "0"`，可用
  `MINERU_GPU` 覆盖，`none` 表示不固定）通过子进程环境表达，服务入口看到已设置的值就不再
  改动。
- 两处默认值必须一致，由 `tests/unittest/test_service_default_gpu.py` 钉住
  `launch.DEFAULT_GPU == device.DEFAULT_CUDA_VISIBLE_DEVICE`。

## 后果

- 多卡机器上，不带参数启动的任何入口都只占第一张卡；需要跨卡扩缩时显式给出
  `CUDA_VISIBLE_DEVICES=0,1`（或 `--gpu 0,1`、`--local-gpus 0,1`）。
- 第二张卡可以稳定留给其他进程，不再依赖用户记得设置环境变量。
- 单卡与无卡环境不受影响：写入的变量对 CPU / MPS / MLX 路径无作用。
