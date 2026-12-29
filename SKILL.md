---
name: ffxiv-vfx-authoring
description: 制作、移植和调试 FF14 / FFXIV 原生特效，包括录像参考、Unity/VRC、AVFX、SCD、场景音乐、VFXEditor 工作区保存稿比对、PMP 打包和单选组合检查。用于排查第 33 层起不显示、旧落点重复发射、挂点跟随、模型 UV 偏移、配色误改动画或 Lightless 单向缺特效。PAP/SKLB 骨骼动作由动画移植技能处理。
---

# FF14 原生特效

## 目标与交付

按实际触发场景还原形状、运动、时序、绑定和声音。交付用户要求的 AVFX、工作区、PMP 或相关音频及必要依赖，给出加载或替换入口。只要 PMP 时，构建材料与报告留在工作目录。

以用户选定的最新保存稿为准。比较工作区内嵌文档、外部源文件和实际替换映射，保留未选文档与已认可效果。按可辨认的视觉层定位节点、资源和时间段。可同时处理相关问题，改动共享父级、索引或材质时复查所有受影响层，保留回退版本。

## 验收与纠错

- **实际画面**　比较主要形状、亮度、比例、起止时刻和移动中的轨迹。验证出生空间、后续跟随、转镜头、循环与后代退出。异常时隔离相关层，分别核实触发、资源、UV、RGBA 运算和可见方向。静帧无法验证运动。
- **原生文件**　写二进制时参照[原生布局](references/native-avfx.md)，核实完整字段、引用重映射和稳定回读。已测版本的保守上限为每个根组 127 个节点、每条曲线 127 个键、每个发射器合计 64 行粒子和子发射器、每条时间轴 32 行事件。声明和实数分别核对，禁用行也占位置。另查活跃峰值及无限后代。
- **绑定与声音**　区分 Timeline 默认 `BnNo` 与行级 `BdNo`，以及 Point ID 与 Name。无声发射省略 `SdNm` 并取消音效索引分配，保留用户要求的独立资源。修改 SCD 核实控制表与实际播放入口，保留原生仍会访问的 Attribute 表，验证切换、停止和宿主销毁。
- **多人同步**　同包单向缺特效时，用实际动作交换施法方向，区分未触发、资源加载失败和加载后不可见。远端专用 TMB 轨道可能未被发送端采集，见 [Lightless 双端排查与补录](references/lightless-sync-case.md)。
- **最终包**　重开交付文件，检查依赖、映射、选项组合和受保护内容。结构审计、编辑器回读、画面对照与游戏运行分别说明。发生崩溃时结合新日志和最小差异修正，在有依据的修复后再试，避免重复运行已知崩溃文件。

## 按问题查阅

- [视觉与运动设计](references/design-and-motion.md) · [跨引擎资源](references/asset-porting.md) · [纹理与材质](references/texture-and-material-debugging.md)
- [绑定与空间](references/binding-and-space.md) · [随机与生命周期](references/random-and-lifecycle.md) · [音效与 SCD](references/audio-and-scd.md)
- 走开后[旧落点又冒出一批](references/random-and-lifecycle.md#旧落点又冒出一批)时，用 `scripts/audit_avfx.py --explain-emission` 核对发射数量、周期、后代寿命与出生空间。
- 已有工作区或 PMP 时，用 `scripts/audit_package.py` 对照[保存稿](references/validation-and-delivery.md#选择当前权威文档)与[成品映射](references/color-and-packaging.md#从成品核对替换对象)。
- [配色与打包](references/color-and-packaging.md) · [验证与交付](references/validation-and-delivery.md)，含 `scripts/audit_avfx.py`、`scripts/avfx_diff.py` 及编辑器离线探针。按本次文件选择保护路径。

## 按症状选读合成示例

示例中的路径、索引和参数用于演示排查步骤。按当前资源和实际运行环境复核，不将预期结果写成实机结论。

- **位置与运动**　[拖尾生长与出生空间](references/trail-motion-case.md) · [Camera 空白画面](references/camera-distance-case.md) · [曲线容量与独立挂点](references/capacity-and-binding-case.md)
- **材质与触发**　[透明图案变色块](references/texture-mask-case.md) · [周期单选与残留](references/selector-lifetime-case.md) · [Lightless 单向缺特效](references/lightless-sync-case.md)
- **声音与布景**　[施法者、目标与 MARK](references/binding-and-mark-case.md) · [SCD 控制表与视觉分层](references/sound-and-layers-case.md) · [场景音乐与独立选项](references/scene-music-case.md)
