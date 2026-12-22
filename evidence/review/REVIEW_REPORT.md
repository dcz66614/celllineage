# P061 CellLineage — T013 独立代码与证据审查报告

- 审查对象：`~/workspace/p061-establishment/P061-celllineage/`，HEAD `63996e3`（release zip SHA-256 `cf8d0dcd…120c4`，248,069 bytes，manifest commit `0d74067`，60 files）
- 规格锚点：`PROJECT_BOOK.md`（534 行）、`IMPLEMENTATION_PLAN.md` T013 卡与 §12、`SPEC_FREEZE.md` A1–A15，均已全文读
- 审查者未参与实现；本报告与 `FILE_COVERAGE.csv` 为仅有写入，未改源码/测试，未 commit
- 覆盖：64 个 tracked 文件逐文件列入 `FILE_COVERAGE.csv`（path/bytes/sha256/reviewed）；61 个已逐文件审阅，3 个标 `reviewed=no`（`uv.lock` 仅抽查、`release/*.zip` 二进制仅哈希核验、`.gitignore` 未读）。本报告与覆盖表自身不入表（自引用哈希）。

## VERDICT: FIX

无 P0；有 3 项 P1（冻结规格/验收锚点未满足），故不能 PASS。核心审计引擎、合成门禁数字与 release verify 在当前 HEAD 复跑均成立；P1 均为“规格写了、实现/门禁没做全”的缺口，不是数字造假。

## 复跑结果（cwd 仓库根，`TMPDIR=~/workspace/p061-establishment/tmp`，`~/.local/bin/uv run`）

| 命令 | exit | 结果 |
|---|---|---|
| `ruff check .` | 0 | All checks passed |
| `mypy src`（pyproject 配置范围） | 0 | Success，19 source files |
| `mypy src scripts`（审查员加跑） | 1 | `scripts/verify_release.py` 11 个类型错误（见 P2-8） |
| `pytest -q` | 0 | **247 passed**，22.49s |
| `python scripts/verify_release.py` | 0 | VERIFY PASS |
| `python scripts/verify_release.py --self-test` | 0 | pristine PASS；一字节篡改 FAIL（4 problems）；截断 FAIL（4 problems） |
| `celllineage synthetic`（tmp 输出） | 0 | 500 fixtures，dev 400 / holdout 100，manifest sha256 `4ef56aa8…17a` 与 evidence 一致 |
| `celllineage audit demo.csv` | 1（有 ERROR，符合契约） | 41 detections / 4 tracklets，ERROR 3 / WARN 1 / UNDETERMINED 1；规则：DUPLICATE_NODE、DUPLICATE_TRACK_FRAME、VALIDATION.DUPLICATE_NODE_KEY、TIME.GAP_EXCEEDED、PAIRWISE_ID_SWAP_CANDIDATE(UNDETERMINED) |
| `celllineage validate-report report.json` | 0 | valid，issues=5 |
| `python scripts/benchmark_audit.py --output-dir <tmp>` | 0 | OVERALL PASS；typical_lineage median 0.687s / **P95 0.816s**；stress_dense median 0.721s / **P95 0.763s**（各 10,000 detections，warm-up+20 runs，限 5s） |

审查员独立探针（tmp 脚本，未入仓）关键数字，当前 HEAD：

- observable_swap：dev 63/63、holdout 17/17 均有 pairwise `WARN`（不是靠 MOTION.OUTLIER 凑数）；swap margin dev min 9.34、holdout min 11.81。
- clean：dev 114 + holdout 26，**0 个被 flag**（ERROR/WARN 均无）。
- unobservable_swap：dev 43/43、holdout 7/7 均 abstain（有 UNDETERMINED 且无任何 ERROR/WARN）。

## P0

无。

## P1

### P1-1 时间逆序（timestamp reversal）完全未实现，门禁也未测

- 规格锚点：PROJECT_BOOK:41 核心检查含“时间逆序”；FR-05（:153）“检查时间逆序、重复时间、超出用户允许范围的缺帧”；§12.1（:396）注入四类含“时间断裂/逆序”。
- 实现：`rules_structural.py`/`normalize.py` 无任何 timestamp 单调性检查（grep `timestamp` 仅出现在 normalize 的可选字段搬运，normalize.py:221,249）；motion 对 `dt<=0` 的 segment 静默跳过（rules_motion.py:446）；generator 的 `time_gap` 类只注入 gap，无逆序 fixture；oracle_fixtures.py 无 timestamp/reversal 逻辑。重复时间（duplicate frame）有覆盖，逆序没有。
- 复现：单轨 frames 0–9、timestamps 9→0 递减、x=frame → 报告仅 1 条 `MOTION.OUTLIER/UNASSESSED`，无任何 TIME/VALIDATION issue。中段逆序（ts 0,1,2,3,2,5,…）反而产生一条误导性 `MOTION.OUTLIER WARN (4,5)`（dt=3 使 speed=0.333 触发 ratio gate），逆序本身仍不报。
- 影响：FR-05 与 §12.1 四类之一只做了一半；week1 门禁的“四类 macro-F1 1.0”是在不含逆序的定义下测的——正是 2026-11-23 教训的门禁测窄形态。修复方向：加 timestamp 逆序规则（或明确以 frame 为唯一时间轴并修订冻结规格，二选一须走规格变更），generator/oracle 补逆序 subtype 后重跑门禁。

### P1-2 UNDETERMINED abstention 范围窄于 §9.4/FR-09 字面，README 宣称过宽

- 规格锚点：§9.4“若两条轨迹运动模型不适用、观测不足、相遇/分裂/融合事件未建模，输出 UNDETERMINED”；FR-09（:157）“证据不足时输出 UNDETERMINED”；A5/A15 诚实性边界。
- 实现：仅三种情形 abstain——close encounter（distance ratio ≤0.35）、ambiguous improvement、close 且历史不足。远距离历史不足 pair 静默（rules_motion.py:103 docstring 明示，测试钉死）；motion 完全不看 parent/event，分裂子代相遇不特殊处理。
- 复现：① 两轨相距 100 平行、frame 0 同起（历史不足）→ 无 swap issue（仅两条 UNASSESSED）。② division_complete 父轨 0–4、两子轨 5–14 交叉（min distance ratio ≈0.45）→ 无 swap WARN 也无 UNDETERMINED，子轨只得 UNASSESSED。③ README:226 “those cases are reported UNDETERMINED” 对上述情形不成立（LIMITATIONS 有部分披露，但 README 句无限定）。
- 说明：A5 的 benchmark 定义（50 个 unobservable fixture）实测 50/50 abstain，数字为真；问题在规格字面与对外宣称宽于实现。修复方向：或扩 abstention（至少 division/fusion 上下文、历史不足的相遇），或收窄 README/LIMITATIONS 措辞并把 §9.4 的适用范围写进规格变更记录。

### P1-3 UI 无“点击节点/边定位 issue”，A9/FR-04 未满足

- 规格锚点：FR-04（:152）“点击节点/边能定位对应 issue”；A9“导入→映射→审计→**点选异常边**→导出”。
- 实现：`ui/lineage_view.py:14` 明示 “No plotly click event is required”；全 UI 无 `on_select`/click handler（grep 仅命中 demo 文案）。现有是反向联动：selectbox 选 issue → 图与 inspector 跳转（AppTest 覆盖且通过）。
- 影响：功能等价性可辩护，但冻结验收字面未满足，且代码注释把偏差写成了设计决定而非已知限制。修复方向：接 Plotly selection 事件，或在 T014 前取得规格层面的等价性确认并记录。

## P2

### P2-1 门禁评分定义宽于 A2/A4（当前数字未因此虚高）

oracle 评分是 fixture/类别级：类别 TP 只需任一映射到该类别且 track 重叠的 flagged issue，不要求 exact rule、双轨、frame、severity；`MOTION.OUTLIER` 可为 observable_swap 计 TP；oracle 无 `division_partial` 错误计数期望（grep 无命中），A4 exact-match 不覆盖该分支（产品行为有 unit test）。缓解事实：审查员探针证实 80/80 observable 均有真 pairwise WARN、clean 0 flag、结构 exact-match + unexplained-extra 守卫在 week1 gate 中存在。故为门禁定义风险而非现行误报。锚点 A2/A4、计划 §7。

### P2-2 ID 规范化碰撞与 `source_node_id` 非 verbatim

`normalize.py:48-66` `_as_id` 把数字样字符串过 float：探针实测 `"001"/"1"/"1.0"/"+1"` 全塌为 `"1"`，`"1e3"`→`"1000"`，`"9007199254740993"`→`"9007199254740992"`（精度丢失，与 `…992` 碰撞）。`docs/INPUT_SCHEMA.md:23` 称 source_node_id “preserved verbatim”，实际同样被规范化。`10` vs `10.0` 碰撞有披露，leading-zero/科学计数/大整数未披露。锚点 FR-02/FR-03。

### P2-3 列映射与单位一致性校验缺口

① `ColumnMap`/CLI `--map` 允许同一源列映射到多个 canonical 字段：探针 x、y 同映射 `"x"` 静默产出对角坐标、无 issue（UI 防重用，core/CLI 不防）。② 坐标单位不一致不校验：normalized 为 px、`AuditConfig(coordinate_unit="um", absolute_speed_limit=5)` 时 motion evidence 仍标 `coordinate_unit: px`，config 的 um 只进 config hash，绝对限速语义含混。③ CLI/UI 限速标签恒为 unit/frame，frame-interval/timestamp 时间基下不改。锚点 FR-02、§9.3（绝对门限须标明坐标与时间单位）、A12。

### P2-4 VALIDATION issue 见证字段与 RULE_CATALOG 宣称不符

探针：`VALIDATION.ILLEGAL_FRAME`/`NON_FINITE_COORDINATE` 的 evidence 只有 `{column, source_rows, value}`，无 `observed`/`threshold`，`limitations=()`。`docs/RULE_CATALOG.md:23-24` 称每条 issue 有 observed/threshold 与 non-empty limitations——对 VALIDATION 类不成立。PROJECT_BOOK §10.3 示例允许空 limitations，故为文档过宣称。锚点 §9.5/A10。

### P2-5 `validate-report` 对一致性篡改 fail-open

探针：删 `run_metadata.report_hash` + 改 summary 四个计数（detections=99999 等）+ graph 节点重复 + `start_frame=99>end_frame=1`，`validate_report_dict`（report.py:521）返回 `[]`，CLI 随之判 valid（hash 只在存在时校验）。校验器不核 summary 与 graph/issues 的一致性、graph 节点 frame 顺序/重复、evidence 非空、metadata 必备键。锚点 §10.3/A10；与 A14 的 release verify fail-closed 不是同一关，但报告防篡改宣称应按此收窄或补校验。

### P2-6 issues.csv 公式注入

探针：track_id `=2+5+cmd|' /C calc'!A0` 原样写入 issues.csv 的 track_ids 与 issue_id 单元格，无 `'` 前缀/转义，电子表格打开可触发公式。本地自有数据场景降低严重度，共享报告场景仍成立。锚点 §11（本地隐私/安全边界）。

### P2-7 `input_sha256` 同名异义

CLI stdout 打印 `input_sha256=<原始文件 SHA>`（cli.py:397，demo 实测 `2af27e37…`），报告顶层 `input_sha256` 是 normalized 输入哈希（实测 `8e0008ed…`），原始 SHA 只在 CLI 报告的 `run_metadata.input_file_sha256`；UI 导出报告无原始上传 SHA。README 把顶层字段称 provenance anchor 而未区分。锚点 §10.3/A10。

### P2-8 release/verify 与类型门禁的边界

verify 当前 bundle 通过且自测篡改/截断必 FAIL，但：不重建 zip 证明字节级确定性（A14 前半靠 builder 设计+历史记录）；不核 manifest commit/dirty 与 HEAD/worktree；`release/` 多余文件忽略；manifest path 含 `../` 不被拒（verify_release.py:50-53 FORBIDDEN_PARTS 无 `..`，:314 `extract_root/rel` 可写出 staging，须 zip/manifest/csv/disk 四方一致才触发，危害有限）。另 mypy 配置 `files="src"`（pyproject.toml:48）排除 scripts，加跑 `mypy src scripts` 有 11 个错误全在 verify_release.py。锚点 A14、计划 §12。

### P2-9 evidence 时效与 provenance

README 指标数字与 `evidence/week1-metrics.json` 一致且 synthetic 边界紧贴指标（A15 满足），但：metrics 生成于祖先 commit `7cdc771`；`full-suite.txt` 为 `03025d1`/241 tests（现 247）；benchmark evidence 记录 git_head `4fa1dbc`（A6 修复提交 `0d74067` 之前，dirty 状态未记录）、`loadavg_start` 与 end 相同（结束时才采样，审查员复跑亦然）。审查员在 HEAD 复跑 pytest/探针/benchmark 数字均复现（见上表），故为证据链标注问题而非数字问题。锚点 A6/A15、计划 §12。

### P2-10 §9.3 公式外的 materiality gate 与静默降维

speed ratio ≥2/≤0.5、accel ratio ≥9、z≥5、min_samples=5 为冻结公式外附加门（有披露、称 dev 校准：dev clean accel-ratio max 6.12、observable min 13.40）。可压掉统计显著但幅度小的异常，属语义取舍。partial-z tracklet 静默降 2D、混合 2D/3D pair 按 2D 比（LIMITATIONS 有披露，issue evidence 无提示）；每条短/匀速轨一条 UNASSESSED 且 summary `undetermined_count` 合并 UNDETERMINED+UNASSESSED（有披露，但稀释身份 abstention 信号）。锚点 §9.3/A12。

### P2-11 隐私门禁范围与依赖面

源码扫描（tests/privacy）不覆盖 subprocess/eval/ctypes/os.system，无 socket 级禁网实测（FR-12 称“离线网络测试与源码检查”）；UI 上传/导出经临时目录落盘（FR-12 字面“本地进程/内存”）；`st.markdown` 未转义用户可控 file_name 等（app.py:458），构造 CSV 可注入 Markdown 链接/图片。pandas/NetworkX 为未用依赖（notices/limitations 已披露）；Python 钉 `>=3.12,<3.13` 窄于 PROJECT_BOOK §7 的 3.11+；直接依赖多未 pin（uv.lock 锁定，README 的 `pip install -e .` 不复现锁定版）。锚点 §11/A8、FR-12。

### P2-12 UI 细节

severity filter 清空后列表为空（与 §6.3“清除过滤回到全局”不符）；改 mapping/config 后旧报告仍展示无 stale 提示，导出对应旧 run；上传签名仅 (name,size)；限速 widget 可填 0 后审计报错；track inspector 速度恒 per-frame 不随时间基；lineage 边着色按“任一端点有 issue”可误导。锚点 §6.2/6.3、A9。

### P2-13 holdout 污染：无证据，但不可完全证明

阈值来源声明为 dev-only 校准，docstring/catalog 给出 dev 数字；审查员探针 margin 分布（dev min 9.34 / holdout min 11.81）与“dev 定门、holdout 有余量”一致，未发现 holdout 调参证据。但 git 历史为粗粒度提交，独立性无法仅从仓库证明；week1 gate 在 pytest 内每跑必读 holdout（阈值已冻结在代码中）。clean 负例为真干净（探针 140/140 无 flag、oracle 结构合法），但分布窄：背景轨刻意远离、margin 宽，缺短碎轨、静止轨、未声明 1/3 子代、external parent、partial-z、时间戳不规则、密集场等；规格所列 clean 家族齐全，故只记外部效度限制。锚点 A1/A3、§12.1。

## FR-01..FR-12 逐条

| FR | 判定 | 依据 |
|---|---|---|
| FR-01 CSV 导入 | PASS | UTF-8/BOM、逗号/tab、50MiB、表头/字段数校验、source row 保留；e2e 覆盖 |
| FR-02 列映射 | 基本 PASS（P2-2/3） | generic+TrackMate preset；sequence 可选默认 "default"（§9.1 与 FR-02 字面有张力，TrackMate 无此列） |
| FR-03 行级校验 | PASS（P2-4） | 非法行转 VALIDATION issue 不崩溃、不静默 |
| FR-04 谱系图 | **FIX（P1-3）** | 分层/着色有；点击定位无 |
| FR-05 时间连续性 | **FIX（P1-1）** | gap/重复时间有；逆序无 |
| FR-06 parent 关系 | PASS | not-found/时间序/多 parent→UNSUPPORTED_FUSION、边不丢（A13） |
| FR-07 division 计数 | PASS | complete=2、partial=1–2、未声明非硬错误（A11） |
| FR-08 运动异常 | PASS（P2-10） | 公式/robust z/UNASSESSED 符合 §9.3，附加 gate 有披露 |
| FR-09 swap 候选 | **FIX（P1-2）** | 残差比较正确、只 WARN 不确认；abstention 范围窄 |
| FR-10 证据见证 | 基本 PASS（P2-4） | 结构/motion issue 见证完整；VALIDATION 类较薄 |
| FR-11 导出 | PASS（P2-5/6/7） | JSON/CSV/HTML、确定性 hash（A7）；校验器/CSV 安全有缺口 |
| FR-12 本地隐私 | 基本 PASS（P2-11） | 无遥测/外链、loopback、usage stats 关；扫描范围与临时落盘为边界 |

## A1–A15 逐条

| A | 判定 | 依据 |
|---|---|---|
| A1 500 fixture dev/holdout 分离 | PASS（P2-13） | seed 20261129，400/100，manifest sha 复现 |
| A2 holdout macro-F1≥0.95 | PASS* | 1.0（四类各 1.0）；*类别定义不含时间逆序，见 P1-1；评分宽松见 P2-1，但探针证实 pairwise 真 WARN 17/17 |
| A3 clean FPR≤5% | PASS | holdout 0/26、overall 0/140，探针复现 |
| A4 硬不变量 100% | PASS* | exact-match 500/500；*oracle 不含 division_partial 错误计数与逆序 |
| A5 unobservable abstention 100% | PASS* | 7/7、50/50；*benchmark 定义内，规格字面更宽见 P1-2 |
| A6 10k P95≤5s | PASS | evidence 0.71/1.06s；审查员复跑 0.816/0.763s，机器已记录 |
| A7 确定性 hash | PASS | 同输入同 hash、generated_at 排除，测试+探针覆盖 |
| A8 离线隐私 | 基本 PASS（P2-11） | 配置/源码扫描/HTML 无外链 |
| A9 UI 主流程 | **FIX（P1-3）** | 导入→映射→审计→导出通；点选异常边无 |
| A10 report/1+见证 | 基本 PASS（P2-4/5/7） | 字段齐全；校验器 fail-open 边界 |
| A11 gap/division 语义 | PASS | 默认 WARN、strict ERROR、partial 1–2、未声明非硬错误 |
| A12 motion WARN/UNASSESSED | PASS（P2-3/10） | 绝对限速用户配置+单位（标签边界见 P2-3） |
| A13 fusion 不丢边 | PASS | UNSUPPORTED_FUSION + 双边保留，e2e 覆盖 |
| A14 release 确定性+verify fail-closed | 基本 PASS（P2-8） | verify/self-test 复跑通过；不重建比对为边界 |
| A15 README 边界宣称 | 基本 PASS（P1-2/P2-9） | synthetic 边界紧贴指标；UNDETERMINED 句过宽 |

## 已知限制（审查本身）

- 未做真实显微数据验证（规格本身排除）；未联网核竞品现状（COMPETITOR_BOUNDARY 自述基于 2026-11-29 调研、公开前须复核）。
- 未在 Windows/真实浏览器跑 UI（AppTest + 本地 health 证据为既有 evidence，审查员未复跑浏览器）；benchmark 仅本 VM 一台机器。
- `uv.lock` 未逐行审（THIRD_PARTY_NOTICES 称 40 runtime + 13 dev，审查员仅抽查计数声明存在，未逐包核版本/许可证）；colorama 许可证 UNKNOWN（win32-only）为已披露待办。
- holdout 独立性、阈值校准过程只能查代码声明与数字一致性，无法从粗粒度 git 历史完全证明（P2-13）。
- 计划 §12 中 review pack、Drive 核验、终审 verdict 等属 T014/终审范围，本报告不判其完成状态。
