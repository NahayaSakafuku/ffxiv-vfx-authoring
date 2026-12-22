# 原生 AVFX：编辑与二进制生成

本资料记录在 VFXEditor 1.9.4.6、VFXEditorCN 1.9.6.0 及部分游戏构建中核对的结构。各项原生限制的适用路径见下文。版本变化时对照已安装编辑器、实际游戏样本与日志。字段未确认就保留，并单独核实原生支持。

上游定位：[VFXEditor 源码](https://github.com/0ceal0t/Dalamud-VFXEditor)、[Wiki](https://github.com/0ceal0t/Dalamud-VFXEditor/wiki)。重点查看 `Formats/AvfxFormat` 中 Main、Scheduler、Timeline、Emitter、Particle、Simple、Model 与 Base/Enums 的读写实现。社区 [VFX 教程](https://docs.google.com/document/d/1ctLkMYFY8D5f33qVJzw4rDdg2IKSXq3lrrW_DnNwjZU/edit) 可提供操作与视觉线索，但其中未知项或推断不是二进制/原生执行证据。

## Chunk 与节点计数

Chunk 头为四字节倒序 tag、uint32 payload 长度，payload 后按四字节补齐。短 tag 的倒序/NUL 规则需照实际编码。未知叶 payload 保留；泛用解析器可能把“看起来像 chunk”的二进制误认成容器，因此写回前必须证明完整字节一致，必要时使用当前编辑器的明确 schema。

`AVFX` 根包含参数和八组节点：

| 计数字段 | 节点 tag | 含义 |
|---|---|---|
| ScCn | Schd | Scheduler |
| TlCn | TmLn | Timeline |
| EmCn | Emit | Emitter |
| PrCn | Ptcl | Particle |
| EfCn | Efct | Effector |
| BdCn | Bind | Binder |
| TxCn | Tex | Texture 路径 |
| MdCn | Modl | Model 缓冲 |

计数在文件中为 int32。上述已验证游戏构建的原生解析分配却使用有符号低字节：超过 127 可跳过数组分配并导致后续崩溃。**生成兼容输出时采用每组 0–127 且声明等于实际节点数。** 这不是所有未来构建的已证明上限，不能通过把计数字段改小来保留更多实际节点。配套审计将此值作为明确标注的兼容策略。

索引重排会影响显式引用、Simple 发射模型、Model/LightModel、参数链接、动画选择曲线、UV 索引和工作区重命名。局部修复可保留不使用的旧节点，避免无意重编号；空间预算不足时需建立完整重映射，不能只改可见分支。

## 四类独立容量与兼容性检查

| 检查对象 | 当前保守制作门槛 | 失败机制与防范 |
|---|---|---|
| 根组节点 | 每组声明与实际均为 0–127 | 前述根数组分配按 signed byte；降低声明不能保留超量节点 |
| 单条曲线 | `KeyC` 与实际 `Keys` 记录均不超过 127 | 标量解析按有符号字节解释键数，超量可能导致读取异常或挂起 |
| 单个发射器 | `PrCn + EmCn` 及实际逻辑行合计不超过 64 | 粒子与子发射器共用固定创建计数区；超量会覆盖曲线缓存及后续指针 |
| 单条时间轴 | `TICn` 与最后一个 `Item` 中的实际行数均不超过 32 | 已观察到每条轴用 32 位标记已启动的行，第 33 行可能与第 1 行共用标记 |

参见[容量边界练习](capacity-and-binding-case.md)。曲线上限直接核对了标量路径，发射器容量直接核对了 Point 创建路径；工具将其作为兼容制作门槛应用，不宣称所有构建／罕见布局都已证明。零键与未分配曲线按对象 schema 处理，不为了此上限强行补键。

已观察的 Point 实例为粒子与子发射器共用 64 个 int16 创建计数槽。越界可能破坏相邻状态，因此无声文件也可能在声音更新处报错。排查时先核对创建行与容量，再根据证据检查声音资源。

单发射器容量按**行位置**检查，包含禁用行；从最后 `ItPr`／`ItEm` 得到实际逻辑行，不把多份累计前缀相加。它不是图元实例总数、`ClCn`、活跃粒子上限或根组节点上限。一次创建量、重复发射和 Simple 槽位还需要单独预算。

需要更多子层时，插入若干单位变换的中间发射器，将链接分配到各自容量内；顶层仍可作为整组调整入口。保持一次创建、父影响、颜色继承、寿命、开始帧、生成延迟及原链接顺序，核对实际创建树无环及是否存在非预期重复到达；新增中间节点本身也消耗根组预算。分组能修容量，不自动证明新层级的实际时序和空间一致。

曲线过密时优先用带误差界的简化，保留首尾、周期、相位和重要拐点；线性曲线可在所有原采样点校验分段误差。Spline、Step、RGB 或角度解包有各自语义，不能通用地隔点丢弃。延长周期可拉开键时间，不应机械地按每 tick 增加一个 key。仅降低 `KeyC`、截断 Keys 或缩短周期会改行为，不能作为计数修复。

## 引用类型和可选字段

| 字段 | 已知编码 | 易错点 |
|---|---|---|
| TC1/TLst | byte 数组 | 不是 int32 Texture 索引；255 是数组未分配值 |
| 其他纹理通道 TxNo | int32 | 不能用它替代 TC1 的 TLst 关联 |
| Particle/Data/MdNo | byte 数组 | 与 Emitter/Data/MdNo 不同 |
| Emitter/Data/MdNo | int32 | 发射形状模型 |
| Smpl/IJMN、VBMN | int32 | 内部发射/绑定模型，可隐藏在 Simple 块中 |
| Smpl 的 bCrN、bBnP 等 | 常为 1 byte | 已知 true 可为 FF；不要一律改写成 4 byte |
| 普通枚举、部分 Bool | 常为 4 byte | 由本字段 schema 决定 |

常见标量未分配值是 -1；某些 binder 字段原生存在 -2 等特殊代码。未知负值要记录并查证，不自动当作零或非法，也不要赋予虚构含义。

`Tex` 和 `SdNm` 的路径写入游戏相对路径。字符串末尾的 NUL 计入 payload 长度，额外对齐字节不计入。检查路径时以首个 NUL 为界，留意其后是否夹有旧文件名。改名时同步核对包内映射和共享依赖。

`Bind` 的 `PrpS / Prp1 / Prp2 / PrpG` 中，`Name` 有单独的写法。已核对的 `AvfxBinderPropertiesName` 对空名写零长度，对非空名写 ASCII、一个 NUL 和三个保留零字节，再补齐至 4 的倍数。这里的补齐计入 payload。例如字面值 `null` 占 8 字节，写成 5 字节再在块外补 3 字节会触发 `binder_name_layout`。只读审计保留旧写法并给出警告。

遇到 `binder_name_lossy`，先保存原件，再对照首轮回写。已测英文版和中文版会替换非 ASCII 字节、去掉首尾空格，并在首个 NUL 处结束读取。第二轮稳定仍可能掩盖首轮丢失的名称。不要自动把名称改成问号，也不要将此规则套到贴图和声音路径。

## Timeline 与 Binder 引用

**前段正常、后段整组不出现**时，按每条 `TmLn` 分别数末个 `Item` 中的 `bEna` 行，含禁用行。不要相加累计前缀，也不要把多条轴合计超过 32 当成超量。32 行是已观察到的启动标记实现对应的兼容门槛。其他客户端需复核，调大 `ClCn` 或把后面的行错峰无法消除标记复用。

举例来说，若 36 行由两个独立图案组成，可按图案拆成 20 行和 16 行。保留原行顺序、启用状态、起止时间、Binder 和目标，更新 `TlCn`、各轴 `TICn` 与累计表。按原触发入口同步 Scheduler 的 `Item`、`Trgr` 和 `TlNo`。若有循环、Clip 或清理事件，逐轴核对 `CpCn`、`ClNo` 与触发语义，避免重复清理或重启。对照拆分前后的事件清单，确认每个原事件恰好保留一次，其他视觉资源未动。再用新实例确认原本缺失的层会按时出现和结束。

在已检查的 VFXEditor AVFX schema 中，Timeline 的 `BnNo` 是时间轴级默认 Binder；时间轴事件行的 `BdNo` 是该行引用的 Binder 索引。`BnNo=-1` 不会自动清除行级 `BdNo`。按事件路由 Caster/Target 时，可禁用默认值并在各行选定所需 Binder；写回前检查每个非负索引都落在实际 Bind 表范围内。其他版本仍需核对当前 schema。

Binder 中的角色侧、点类型、Point ID 和 Name 字符串是不同字段。Point ID 是什么命名空间、是否受点类型选项约束，要从当前编辑器控件、读写实现和已工作的匹配样本确认。不要把骨骼名写入 Name 来代替数值 Point ID，也不要假定填写其中一个会让另一个自动生效。若特效挂在动作上，预览中的 Caster/Target 选择还要在会提供目标 Actor 的实际动作中验证。

Camera 的 `BnVr=3` 只选定类型；`Data/Dst` 为有符号距离曲线，其可见方向不能由类型名、正数距离直觉或 Billboard 枚举推出。构建时对照完整的同类原生节点，并按[Camera 空间资料](binding-and-space.md)验证镜头前后方向；通过读写与引用检查仍可能整组位于不可见侧。

可选字段**缺失**与**已分配但为空**不同。实测空 `SdNm` 曾创建非空原生资源指针导致 Spawn 崩溃。无音效应省略整个 `SdNm` chunk、`SdNo=-1`。有音效则使用合法 NUL 终止的资源路径并验证引用。这个区别也适用于审视其他可选字段，而不是声称所有空字段都一定崩溃。

这条 AVFX 取消分配规则不适用于删除 SCD 内部表：需要播放的 Sound 仍可能被原生代码无条件查 Attribute，零表偏移曾造成播放崩溃。SCD 控制中性化与容器验证见[音效与 SCD](audio-and-scd.md)。

## 累计表：不要把末表直接复制多次

编辑器写法包含多个同 tag 累计容器，读者通常使用最后一个：

- Scheduler：`ItCn` 与 `Item`，`TrCn` 与 `Trgr`。每个 `Trgr` 前缀包括全部正常 Items，再附逐项累计的触发器；已核对编辑器按 12 个触发槽读取，不随意删除触发槽布局。
- Timeline：`TICn` 与 `Item`，分行 tag 为 `bEna`，另核对 `CpCn`/`Clip`。
- Emitter：`PrCn` 与 `ItPr`、`EmCn` 与 `ItEm`，分行 tag 为 `bEnb`；每个 `ItEm` 前缀包含全部粒子行，之后才是累计发射器行。

标准新布局中 Emitter 行含 26 个标量叶、312 字节；原生旧布局还有更短变体。优先从完整匹配样本取行。检查声明数量、最后表逻辑数量和各累计前缀，避免把序列化重复容器数误算成活跃粒子数。

## 曲线、寿命与父子空间

曲线一般由 `KeyC`、`BvPr`/`BvPo`、可选 `RanT` 与 `Keys` 组成。每 key 16 字节 `<hHfff>`：int16 时间、uint16 插值、三个 float。标量值存第三个 float，前两个是样条柄；RGB 曲线三个 float 是颜色，不能用标量解释。已知插值 0=Spline、1=Linear、2=Step；后行为 0=Const、1=Repeat、2=Add。

`Pos/Rot/Scl` 含 `ACT/ACTR` 及各轴曲线；`ACT=1` 可表示使用 X 同步其他轴。缺失轴是未分配，不等于显式零。角度在文件中是弧度。键时间必须符合 int16、递增及目标插值语义；不要用有限差分线性采样假装已执行原生 Spline。

Emitter/Particle `Life` 常是 `Val` float、`ValR` float、`Type` int 的容器；也存在原始 int32 -1 的禁用/无限形式。Binder Life 的编码不同。根据当前对象 schema 处理；时间单位是否等于某个固定 Hz 应由录像或原生资料校准，PAP 采样率不能证明 AVFX 的时间基准。

在本资料所列 EXE 的普通 Point 创建路径中，`IPbL`／`bOvr` 选择目标时长，再以**子定义自身 Life / 目标时长**计算正寿命实例的时间比例；实例仍保留子定义 Life。定义 Life=-1 时，有限 Override 不能使其到期。`IPbL` 取得父总 Life，不是剩余寿命。父结束也不递归强删无限后代；完整语义、动画变速及重复触发名额释放见[随机触发与生命周期](random-and-lifecycle.md)。

已用到的父影响 `PICd`：2=AllAlways、3=AllInitial；0/1/4/5 等含位置与选项组合，需查看 Enums。颜色影响 `PICo` 独立。Simple `bBnP` 是内部粒子 Bind Parent，不能只改外部发射器父影响就认定内部粒子必然跟随。

Emitter `RBDT` 和 Particle `RBDT` 在已核对的编辑器中使用同一个 RotationDirectionBase 枚举；Particle 的 `RoOT` 与 Emitter 的 `ROT` 标签不同。迁移曲线到父级时按当前字段 schema 核对，不能凭相似／不同字段名判定合法性或渲染等价性。

持续粒子一般一次创建：已知样本使用 `CrTm=1, CrCn=1`。持续发射的有限粒子可用 `CrTm=0` 与有限寿命。不要仅看发射器 Life；检查粒子管理器及其 Simple 子粒子的寿命、循环和新生标志。

`ClCn` 是活跃直接子对象上限，和单父最多64条创建记录的容量是两回事；粒子与子发射器会共同占活跃名额。`CrTm=0` 在出生时也可能尝试创建；`StFr` 是年龄预推，不是首次等待。需要互斥选择或定时首次出现时，按[随机触发资料](random-and-lifecycle.md)分别检查数量、概率、周期及空闲条件。

## 图元、纹理与深度

常用 `PrVT`：Powder=1、Model=5、Polyline=6、Quad=8、Disc=12。各类型使用自己的完整布局，`Data` 是否存在也按其 schema 和工作样本保留。已知 `RMT`：Blend=0、Multiply=1、Add=2。`RBDT`：ScreenBillboard=5、CameraBillboard=6、None=10。这些枚举只说明选择，不证明最终 shader 行为。

TC1 `TCCT`/`TCAT` 分别对应编辑器 `Textures → TC1 → Calculate Color / Calculate Alpha`；它们与 `RMT` 的最终混合模式是不同设置。已核对布局中 `Add / Max` 编码为 `TCCT=1, TCAT=1`；可用于局部对照，实际效果需按图元验证。`bC2A`、继承颜色和 Palette 侵蚀也可能改变透明度。隔离验证与证据边界见[纹理与材质排查](texture-and-material-debugging.md)。

`UvSN`：Particle 根上常表示 `UvSt` 数量，纹理通道中表示所选 UV 组。`UvSt/Scl`、`Scr` 是轴曲线，`Rot` 是标量角曲线；滚动可用 Add 后行为。Sprite 通常 Clamp，连续噪声可 Repeat，依据素材与目的选择。

UV 原点需要结合最终模型缓冲和 `UvSt` 的取样变换理解；源软件中看似正常的 0–1 UV 不保证与目标原生模型布局相符。中心化偏移、V 翻转和图集格变换分别核对，不将某次 Blender 偏移直接套到已有正确模型、Quad 或所有通道。

`DsDt`=Depth Test、`DsDw`=Depth Write、`DsSp`=Soft Particle、`DpOf`=Depth Offset。全局 `SPFR` 影响交界淡化。物理 Y、深度偏移和软化是不同因素；不能由正 Y 推导“绝不穿地”，也不能把禁用软粒子视为贴地特效通用修复。

## 绘制/发射模型与 Simple

已核对的模型缓冲：

| tag | 记录大小 | 解释 |
|---|---|---|
| VDrw | 36 byte/顶点 | half4 位置，4byte法线、切线、RGBA，各4组 half2 UV |
| VIdx | 6 byte/三角形 | 三个 16bit 索引；已检代码按有符号 short 读取，保持索引可表示 |
| VEmt | 28 byte/点 | 6float 位置/法线 + 4byte颜色 |
| VNum | 2 byte/序号 | 发射顺序，与实际发射点数核对 |

绘制模型必须有有效 VDrw/VIdx；仅用作发射形状的模型可以没有绘制缓冲。检查最终编码后的有限值、三角形索引及退化面积，不把“存在 VEmt”当作可绘制证明。

`audit_avfx.py` 从 `PrVT=5` 的 `Data/MdNo` 反查绘制用途。`models[].draw_particles` 给出引用它的粒子序号，未推断这些粒子是否会被触发。已指向模型却缺少顶点或索引时报告 `model_draw_buffers`，仅有未分配值时提示 `model_unassigned`。`degenerate_triangles` 按写入后的半精度 XYZ 统计零面积面。出现警告时，检查缩放、量化、重复索引和形变目标。极小但仍有面积的面不会按任意尺寸阈值被剔除。

Simple 重要项：`CCnt` 槽位、`CrIL` 内部寿命、`CrI/CrIR/CrIC` 新生节奏、`bCrN` 死后更新、`bBnP` 绑定父级、`IJMN/VBMN` 模型、`CrAX/Y/Z` 出生区域、`SBX/SBY/SEX/SEY` 起终尺寸。已知颜色数组 `Cols` 为四个 RGBA（16 byte），`Frms` 为四个 int16（8 byte）。启用 Simple 时核对对应固定数组、帧序和正图集行列；对本任务之外的原生罕见布局先诊断，不武断替换。

Simple 的 UV interval/loop 标签不足以证明实际每一格的播放时序。模型采样顺序也不由字段名保证随机。使用可视隔离样本确认；需要确定分布时可采用已验证的随机出生区域或独立中心，但不把某个项目的数值作为默认。
