# TS SPARK 希沃助手

面向希沃一体机与智慧黑板的班级日常管理工具。原生 Qt 6 触屏界面，按用户安装、不弹 UAC，数据留在本机。

本仓库是 **完整开源版**：程序源码、课堂检测、打包脚本全部公开，**没有隐藏或删减课堂检测代码**。

- 官网：<https://lugui906.github.io/seewo-assistant/>
- 许可证：程序代码 **GPL-3.0**；页面文案与图片 **CC BY-NC-SA 4.0**（见 `CONTENT-LICENSE.md`）

## 完整开源说明

课堂检测是本项目的核心功能，也是完整开源的，包含它用到的全部代码：

| 模块 | 文件 | 说明 |
|---|---|---|
| 课堂检测主界面与计时 | `qt/monitor.py` | 定时 / 随机 / 分贝触发拍照；座位图标定；记录表；MD / Excel 导出；双模式归并 |
| 双模式巡查 | `qt/dualwatch.py` | 本地哨兵（ROI 方差、帧差、质心位移、持续时长）+ 云端快照交替；事件归并、置信度、影子日志；语义提示词 |
| 迟到检测 | `qt/late.py` | 前后两张照片人数对比，记录中途落座的同学 |
| 人数与座位分析 | `qt/count.py`, `qt/seats.py` | 座位网格、阵列坐标「第 N 排第 M 列」 |
| 分贝采集与触发 | `qt/audio.py` | sounddevice 采集 + IEC 61672 A 加权 + 相对基线 |
| 本地视觉推理 | `qt/visions.py`, `qt/asr_local.py` | NanoDet 检人、MediaPipe FaceMesh 头姿、faster-whisper 本地语音识别 |
| 下课留证与记录仪 | `qt/classover.py`, `qt/recorder.py` | 任务栏留证 + 15 秒录像、双路 MP4 分段落盘 |

没有闭源插件、没有加密脚本、没有功能开关。

启动器（`qt/app.py` 的 `FEATURES`）完整列出 9 个入口，**课堂检测入口在开源版里默认显示，不做任何隐藏**；托盘菜单复用同一份清单。分发安装包的启动器入口如需精简，可直接删改 `FEATURES`，源码里课堂检测模块始终完整保留。

## 功能

| 功能 | 说明 |
|---|---|
| 一键下课 | 桌面定格但不显示提示文字；截任务栏（裁掉时间区域）→ 拍照 → 录 15 秒视频 |
| 分贝检测 | 实时显示相对安静环境的涨幅，支持重设基准 |
| 课堂检测 | 定时 / 随机 / 分贝触发拍照，结合座位图识别「不在座位上」与 7 类问题行为；只记穿着描述，不记性别长相 |
| 迟到检测 | 上课后前后对比，找出中途坐下的人 |
| AI 助手 | 托盘常驻，键盘 / 录音提问，回答自动复制 |
| 班级记录仪 | 屏幕与摄像头双路 MP4，每 60 秒落盘一段，摄像头每 10 秒快照 |
| 上报班主任 | 通过 Aaim 后台发送 QQ 消息，不抢键鼠 |
| U 盘管理 | 托盘常驻，右键安全弹出 |

## 目录

```
qt/                程序源码
  app.py           总入口
  monitor.py       课堂检测
  dualwatch.py     双模式巡查
  late.py          迟到检测
  count.py / seats.py
  audio.py / decibel.py
  visions.py / asr_local.py
  classover.py / recorder.py / report.py
  ball.py / ballhost.py / tray.py
  ui.py / tiles.py / icons.py / settings.py / core.py
  icons/*.svg      矢量图标
  ui-preview/*.png 界面截图
build-tools/       打包脚本（PyInstaller exe + MSI）
docs/              机制说明（双模式巡查、视频分析等）
index.html         官网介绍页
```

## 运行

源码运行需要 Windows 10/11（用到 Win32 截屏、摄像头、注册表），Python 3.12 与以下依赖：

```bash
pip install PySide6 opencv-python numpy Pillow sounddevice scipy acoustics pyloudnorm tabulate openpyxl mediapipe onnxruntime faster-whisper av
python qt/app.py
```

部分 AI 功能需要本机已安装并配置 **Aaim**（默认读取 `~/.aaim/config.json` 的模型配置），
本地视觉与语音识别需要的模型文件（NanoDet、FaceMesh、faster-whisper）体积较大，不在仓库内，按需放到 `models/`。

## 打包

```bat
python build-tools\build_exe.py
python build-tools\build_msi.py
```

`build_exe.py` 用 PyInstaller 打成 onedir，`build_msi.py` 用 `msilib` 生成按用户安装的 MSI。
需要把依赖装到 `lib/`、语音模型装到 `lib_asr/`、模型放到 `models/`（这些是第三方二进制，未纳入 Git）。

## 数据位置

全部在本机 `文档\TS SPARK\`：

| 目录 | 内容 |
|---|---|
| 下课拍照\日期\ | 任务栏留证、照片、15 秒录像 |
| 课堂检测\日期\ | 检测记录与导出文件 |
| 课堂检测\座位图.json | 座位图分析结果 |
| 迟到检测\日期\ | 对比照片 |
| 班级录像\时间\ | 屏幕 / 摄像头 MP4 与快照 |
| 上报记录\ | 文本记录 |
| 日志\ | 运行日志 |

## 隐私

- 课堂检测 / 迟到检测的照片只放内存，不写日期目录；交给 AI 看图时临时写一个 jpg，调用完立刻删除。
- 人物只报穿着描述（颜色、款式、图案），不记录性别与长相。
- 设置中心提供「一键清空」，可删除所有图片与视频，保留设置和座位图 JSON。
- 只保留当天的检测目录，启动时自动清理更早的记录。

## 许可

- 程序代码： GNU General Public License v3.0（见 `LICENSE`）
- 页面文案、图片与截图： CC BY-NC-SA 4.0（见 `CONTENT-LICENSE.md`）

TS SPARK 名称与标识不在上述许可范围内。
