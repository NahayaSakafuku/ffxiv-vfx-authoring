# FF14 VFX Authoring

**用 Codex 制作、移植和调试《最终幻想 XIV》原生特效。**

可以从参考录像、Unity / VRChat 素材或已有的 VFXEditor 工作区开始。这个 Skill 帮助 Codex 把画面拆成可编辑的图层，处理运动、挂点和声音，并按需求交付 AVFX、VFXEditor 工作区或 Penumbra 模组包（PMP）。

仓库包含 [Skill 入口](SKILL.md)、制作指南、9 个合成案例和可选的离线检查工具。制作时需要自行提供素材与目标文件。

## 安装

在 Windows PowerShell 中执行以下命令，将 Skill 安装到当前用户的 Codex 技能目录。需要先安装 Git。

```powershell
git clone https://github.com/NahayaSakafuku/ffxiv-vfx-authoring.git "$HOME\.agents\skills\ffxiv-vfx-authoring"
```

也可以通过 **Code → Download ZIP** 下载并解压。把包含 `SKILL.md` 的文件夹改名为 `ffxiv-vfx-authoring`，连同子目录放入 `~/.agents/skills/`。仅在某个项目内使用时，放入该项目的 `.agents/skills/` 即可。确认文件夹里能直接看到 `SKILL.md`。

打开新的 Codex 会话，输入 `$ffxiv-vfx-authoring` 并描述任务。

## 第一次使用

提供**参考素材、触发方式、需要保留的内容和交付格式**。如果手边有多个版本，请指出以哪份保存稿为准。

**从参考录像制作拖尾**

> $ffxiv-vfx-authoring 参考所附视频第 2 到 4 秒的武器拖尾。挥动时亮点跟随刀尖，旧轨迹留在原处逐渐消失。先交付一个能在 VFXEditor 里预览的工作区。

**排查透明图案变成白块**

> $ffxiv-vfx-authoring 以刚保存的工作区为准。地面图案在游戏里变成了白色方块，请隔离这一层，检查纹理 Alpha、UV 和 TC1 运算。保留其他图层、挂点和声音，另存修正版。

**制作颜色差分**

> $ffxiv-vfx-authoring 把蓝色流光改成金色，保留白色亮点、透明度和运动节奏。比较修改前后的字段，只交付 PMP，并说明哪些效果还需要进游戏确认。

## 常见问题与指南

| 想解决的问题 | 从这里开始 |
| --- | --- |
| 从 Unity 素材还原粒子、拖尾和节奏 | [跨引擎资源](references/asset-porting.md) · [运动设计](references/design-and-motion.md) |
| 转动镜头时特效漂移，或整个画面不可见 | [绑定与空间](references/binding-and-space.md) · [Camera 距离对照](references/camera-distance-case.md) |
| 图案变成色块、细线粘连 | [纹理与材质](references/texture-and-material-debugging.md) |
| 随机效果只触发一次，切换后仍有残留 | [随机与生命周期](references/random-and-lifecycle.md) |
| 音效干扰原声，场景音乐切换异常 | [音效与 SCD](references/audio-and-scd.md) · [场景音乐选项](references/scene-music-case.md) |
| Lightless 同步时只有一方看不到效果 | [双端排查与补录](references/lightless-sync-case.md) |
| 检查节点容量、资源映射与模组选项 | [AVFX 结构](references/native-avfx.md) · [配色与打包](references/color-and-packaging.md) |

骨骼动作移植和 PAP / SKLB 制作见 [FF14 Animation Port](https://github.com/NahayaSakafuku/ffxiv-animation-port)。

## 离线检查工具

以下命令在仓库根目录运行。Python 工具只依赖标准库，读取输入文件并输出 JSON。第一条使用合成数据，可直接运行。后两条请把示例文件名换成自己的 AVFX 路径。

```powershell
# 运行自测，无需游戏或素材
python -B scripts/audit_avfx.py --self-test

# 检查结构、计数和引用，包括禁用项
python -B scripts/audit_avfx.py effect.avfx --strict-disabled

# 比较两份文件，列出发生变化的叶字段
python -B scripts/avfx_diff.py baseline.avfx candidate.avfx
```

默认比较模式下，发现字段差异时退出码为 `1`。如果只允许特定字段变化，可使用 `--allow-change`。需要保护一组节点时使用 `--protect`。

可选的[编辑器探针](scripts/editor_probe/)需要 Windows、.NET 10 SDK 和本机安装的 VFXEditor 程序集。构建步骤和示例见[验证与交付](references/validation-and-delivery.md)。

**离线检查的范围**　结构审计和编辑器回读通过后，仍需在游戏中核对实际画面、声音、循环与多人同步。分享诊断报告前，请检查其中的本机路径和资源信息。

## 交流群（帮挂，不是我的群）：1124679403
