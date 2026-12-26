# 客厅影院的米家中枢规则

本目录把设备规格和观影参数编译为一张**新建、停用**的极客版规则图。编译和测试都在本地运行，不登录中枢、不连接设备、不读取会话文件。仓库只包含虚拟样例。家庭设备清单、变量标识、生成结果和备份都应保存在仓库外的私有目录。

Jellyfin 识别目标客户端的播放状态。HA 只按白名单将字符串事件转发到米极桥。中枢保存快照、判断本地模式、计时并操作灯帘。HA 无需读取人在状态或直接操作客厅灯帘。不要将播放事件接到会重复切换的观影按键入口。

## 事件与行为

| 米极桥事件 | 中枢动作 |
| --- | --- |
| `cinema.start` | 首次接管先保存灯光和客厅模式，关闭指定布帘、纱帘，分两档降至观影亮度 |
| `cinema.kids` | 首次接管也保存快照，保留儿童照明，不动窗帘。儿童暂停后继续播放也发这个事件 |
| `cinema.pause` | 在当前会话内调整到暂停亮度 |
| `cinema.resume` | 分两档降至普通观影亮度 |
| `cinema.credits` | 在片尾分三档调整到片尾亮度。暂停后仍处于片尾时可重发 |
| `cinema.stop` | 仍持有控制权才恢复灯的开关状态、原本亮着的调光灯亮度和此前的客厅模式。窗帘维持现状 |
| `cinema.heartbeat` | 播放和暂停期间每 60 秒独立发送，持续刷新控制期限，不触发灯帘动作 |
| `cinema.release` | 主动放弃自动控制，保留灯帘现状。本次播放的后续动作均忽略，直到收到停止或心跳到期 |

只允许 `start` 和 `kids` 从空闲开始。已处于人工观影模式时不接管。相同阶段的重复事件不写设备。连续换片不重拍快照，首次进入普通观影时才合帘，每轮最多一次。旧的延时亮度动作执行前再次核对阶段、总开关、离家、模式和控制权。当前版本按 1 秒间隔分档改变亮度，实际过渡速度取决于灯具。

**恢复边界**　原本关闭的灯恢复为关闭。强行恢复这类灯的关机亮度记忆可能引起闪灯，所以不会写入。局部灯具的物理单键若没有更新中枢的模式或控制权，无法由这张图识别为接管，请将对应人工操作接入本地释放逻辑或发出 `cinema.release`。人工切换房间模式、离家或关闭总开关都会让出控制权。放弃控制时仅清理仍属于本规则的模式标记，避免覆盖后来的手动设置。

## 离线生成

使用 Node.js 22 或更新版本和 xgg 3.5.0 或 3.6.2。默认沿 PATH 定位 xgg 对应安装包，非标准位置可将 `XGG_NODE_ENTRY` 指向其 `dist/cli.js`。生成器使用与 CLI 相同的核心库，并限制可用版本。版本变化后须复核卡片与引脚规范。

在本目录执行以下命令即可验证示例。示例配置的标识和 MIoT 规格仅用于测试。

```bash
umask 077
WORK="$(mktemp -d)"
node check.mjs
node check.mjs --example > "$WORK/example.json"
node build.mjs "$WORK/example.json" "$WORK/preview"
XGG_AUTO_UPDATE=0 xgg rule validate --body "$WORK/preview/rule.json"
```

真实配置需由同一家庭的**目标中枢**只读清单和实时设备规格生成。替换样例的全部虚拟设备与变量，选择新时间戳作规则 ID。请勿直接安装样例。

| 私有配置字段 | 取值与证据 |
| --- | --- |
| `id` | 未占用的 13 位时间戳字符串。对应局部变量范围 `R<id>` |
| `devices` | 按自定义别名索引。每项含 `did`、`model`、`pushAvailable` 和完整 `spec`。前者来自 `xgg device list`，后者取 `xgg device spec <did>` 机器输出中的 `.spec` |
| `bridge` | 中枢虚拟事件设备别名 `device`、服务 `siid`、虚拟事件的字符串参数 `piid`。须支持事件推送 |
| `lights` | 每项指定 `device` 和 `siid`。所有灯必须有可读写的布尔属性 `on`。未设 `levels` 的射灯或继电器在观影时关闭 |
| `levels` | 调光灯须有可读写的 `brightness` 和 `[1,100,1]` 值域。按灯设置 `play`、`pause`、`kids`、`credits`。样例为两路播放 5% 和 3%，暂停 20%，儿童 35%，片尾 30% |
| `curtains` | 每一路指定 `device`、`siid` 和 `close`。须从 `motor-control` 的 `value-list` 取到唯一的 Close 枚举。多路电机要核实每条服务对应的实际侧别 |
| `globals` | 现有的四个全局数值变量 ID。`enabled` 为 1 才允许动作，`away` 为 0 才允许动作。`mode` 表示房间模式，`owner` 表示当前控制者。后两者必须允许本图写入，且 0 为自动或空闲 |
| `owner`、`movieMode` | 本图独占且不与人工场景重复的控制者数值、已有客厅观影模式的数值。应以旧图的读回结果为准 |

中枢亮度来自以上四档配置。米极桥只收到事件名，单独修改网页上的百分比参数不会改写已安装的卡片。若要更换亮度，应重新生成并审核新图，切换时避免两张图同时执行。

用准备好的私有配置运行 `node check.mjs "$WORK/private.json"` 以及 `node build.mjs "$WORK/private.json" "$WORK/draft"`。输出目录必须尚不存在。将 `WORK` 设成自己的私有目录。

## 验收与部署

`compiler.mjs` 用内存设备清单和规格驱动 xgg 的 typed 节点生成器。每张卡只在内存中构造。最终图通过规格和变量类型检查、严格拓扑检查、可达性检查后才写文件。生成结果包括禁用空图 `empty.json`、禁用整图 `rule.json`、局部变量定义 `variables.json`、外部变量依赖 `globals.json` 和静态检查摘要 `summary.json`。

| 需求 | 图上的关键路径 |
| --- | --- |
| 播放事实 | `deviceInput.output` 接事件分支，多路事件以 `signalOr.inputN` 合并 |
| 本地条件 | `varGet.input` 触发后分别从 `output`、`output2` 走满足和不满足分支 |
| 保存与恢复 | `deviceGetSetVar.input` 读取到局部数值变量。开关以 0 或 1 分支并写布尔常量。普通亮度通过数值变量恢复 |
| 保护和延时 | `delay.output` 后再次检查，`varChange` 触发时重新读取当前值。写物理设备只走 `deviceOutput.trigger` |
| 失联处理 | `onLoad.output` 启动 15 秒一次的本地循环，停用规则结束轮询。超过 180 秒未收到有效心跳后，下次检查释放控制，不会自行开灯或开帘 |

局部变量 `phase` 对应空闲 0、普通 1、儿童 2、暂停 3、片尾 4、恢复 5、人工接管 6、采集 7。采集前把每个快照槽置为无效值，读数有效后才进入下一步。采集与恢复阶段不允许心跳延长时限。

**只在已授权的目标网关上暂存新图**。先留好私有备份并禁止其他编辑者同时修改。以下命令需要有效的目标网关会话及 jq。它们会创建新图和局部变量，最后保持停用。中途失败应先读回当前状态，禁止直接重放写命令。

```bash
set -euo pipefail
umask 077
DIR="$WORK/draft"
RID="$(jq -er '.id' "$DIR/rule.json")"
export XGG_AGENT_MODE=1 XGG_SNAPSHOTS_DIR="$WORK/snapshots"
mkdir -p "$XGG_SNAPSHOTS_DIR"
while read -r KEY; do
  xgg variable get-config --scope global --id "$KEY" --expect-type number
done < <(jq -r '.[]' "$DIR/globals.json")
xgg rule set --body "$DIR/empty.json" --expect-absent
xgg rule view "$RID" | jq -e '.cfg.enable == false and (.nodes|length) == 0'
while IFS=$'\t' read -r KEY VALUE LABEL; do
  xgg variable create --scope "R$RID" --id "$KEY" --type number --value "$VALUE" --name "$LABEL"
done < <(jq -r 'to_entries[] | [.key,.value.value,.value.userData.name] | @tsv' "$DIR/variables.json")
xgg rule set --body "$DIR/rule.json"
xgg rule layout "$RID"
xgg rule validate --rule-id "$RID" --spec-aware
xgg rule lint --rule-id "$RID" --strict
xgg rule view "$RID" > "$WORK/readback.json"
jq -e '.cfg.enable == false' "$WORK/readback.json"
```

启用前比对节点、出线和启停状态，确认规格校验、严格检查均无错误或未处理的警告。CLI 读回后可按 F5 刷新米家网页。实际部署前核对既有客厅补光、重入、回家与无人收灯条件，保证观影中不自动补亮。沿用原有中枢的电视保灯和无人计时，HA 只转发跨平台事实。禁止再建立第二套 HA 灯光动作。

`check.mjs` 沿编译结果的真实引脚模拟事件和断言。它不能证明固件的动作时序、变量写入回执、启停后状态持久性、网络故障和设备实际响应。实机验收应分开观察首次播放、暂停中进入片尾、连播、儿童模式、人工改场景、离家及桥断开，核对日志、变量、灯光和帘位。遇到误动作先停转发，仍能接收时发送 `cinema.release`，再停用并读回本次新增规则，确认房间控制权已交还。不要删除或覆盖原有自动化。
