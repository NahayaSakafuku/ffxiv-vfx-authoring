# FF14 VFX Authoring

**用 Codex 制作、移植和调试《最终幻想 XIV》原生特效。**

可以从参考录像、Unity / VRChat 素材或已有的 VFXEditor 工作区开始。这个 Skill 帮助 Codex 把画面拆成可编辑的图层，处理运动、挂点和声音，并按需求交付 AVFX、VFXEditor 工作区或 Penumbra 模组包（PMP）。

仓库包含 [Skill 入口](SKILL.md)、制作指南、9 个合成案例和可选的离线检查工具。制作时需要自行提供素材与目标文件。

## 安装

如果已有本地仓库，在要使用的分支上打开 PowerShell，从仓库根目录执行下列命令。Git 会将当前已提交的版本复制到用户的 Codex 技能目录。目标目录应当不存在或为空。

```powershell
git clone --no-hardlinks . "$HOME\.agents\skills\ffxiv-vfx-authoring"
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
| 装饰跟着角色，旧粒子要留在原地 | [出生后的位置继承](references/binding-and-space.md#模型随身旧粒子留在世界空间) |
| 走开后，原来的落点又冒出一批 | [发射周期与数量来源](references/random-and-lifecycle.md#旧落点又冒出一批) |
| 转动镜头时特效漂移，或整个画面不可见 | [绑定与空间](references/binding-and-space.md) · [Camera 距离对照](references/camera-distance-case.md) |
| 图案变成色块、细线粘连或偏了半张图 | [纹理与材质](references/texture-and-material-debugging.md) · [模型 UV 对照](references/texture-mask-case.md#模型图案偏了半张图) |
| 随机效果只触发一次，切换后仍有残留 | [随机与生命周期](references/random-and-lifecycle.md) |
| 音效干扰原声，场景音乐切换异常 | [音效与 SCD](references/audio-and-scd.md) · [场景音乐选项](references/scene-music-case.md) |
| Lightless 同步时只有一方看不到效果 | [双端排查与补录](references/lightless-sync-case.md) |
| 检查节点容量、资源映射与模组选项 | [AVFX 结构](references/native-avfx.md) · [配色与打包](references/color-and-packaging.md) |
| 工作区已保存，导出的特效却像旧版 | [对照嵌入稿、外部文件和替换路径](references/validation-and-delivery.md#选择当前权威文档) |

骨骼动作移植和 PAP / SKLB 制作见 [FF14 Animation Port](https://github.com/NahayaSakafuku/ffxiv-animation-port)。

## 离线检查工具

从仓库根目录运行，使用 Python 3.10 或更新版本，只需标准库。以下两条自测使用合成数据，无需游戏或素材。

```powershell
python -B scripts/audit_avfx.py --self-test
python -B -m unittest discover -s tests
```

**检查实际特效**　把示例文件名和粒子序号换成当前工程的值。工具只读输入，默认将 JSON 写到控制台，可用 `--output-json checks/report.json` 另存报告。

```powershell
# 核对结构、容量、禁用引用、发射周期和继承方式
python -B scripts/audit_avfx.py effect.avfx --strict-disabled --explain-emission

# 比较两份文件，列出发生变化的叶字段
python -B scripts/avfx_diff.py baseline.avfx candidate.avfx

# 只允许第一个粒子的这条 RGB 曲线改色，保留时间和插值
python -B scripts/avfx_diff.py baseline.avfx gold.avfx --allow-rgb "/Ptcl[0]/Col[0]/RGB[0]/Keys[0]"
```

默认比较发现字段差异时退出码为 `1`。`--allow-change` 允许指定字段或子树变化，`--protect` 要求指定子树存在且保持不变。仅需调色时，查看 `rgb_checks[].changed_keys`，确认确实改到了目标键。见[比较规则](references/validation-and-delivery.md#配套-python-工具)。

**核对保存稿和成品**　直接指定 `.vfxworkspace` 或 `.pmp`，工具在压缩包内核对文件并检查 CRC。

```powershell
# 列出工作区文档、启用状态、替换路径和实际文件哈希
python -B scripts/audit_package.py saved.vfxworkspace

# 核对该游戏路径的所有候选是否都与定稿一致
python -B scripts/audit_package.py effect.pmp --expect "vfx/example/shine.avfx" current.avfx

# 逐个试算单选组合，定位只在特定选项下缺失的贴图或音效
python -B scripts/audit_package.py effect.pmp --check-options
```

`--expect` 适合所有候选应当相同的路径。多个配色有意替换同一路径时，先看各自的映射和哈希。默认检查支持 PMP v3 和 v4。`--check-options` 仅覆盖 Single 组选项和直接 Files 映射，默认上限为 4096 种组合。外部依赖、组间冲突和不支持的配置见[成品核对](references/color-and-packaging.md#从成品核对替换对象)。

可选的[编辑器探针](scripts/editor_probe/)需要 Windows、.NET 10 SDK 和本机安装的 VFXEditor 程序集。构建步骤和示例见[验证与交付](references/validation-and-delivery.md)。

**离线检查的范围**　结构审计和编辑器回读通过后，仍需在游戏中核对实际画面、声音、循环与多人同步。分享诊断报告前，请检查其中的本机路径和资源信息。

## 交流群（帮挂，不是我的群）：1124679403
