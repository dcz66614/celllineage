# P061 CellLineage — T013R 独立复审报告（第二轮）

- 审查对象：`~/workspace/p061-establishment/P061-celllineage/`，HEAD `ad4c7c0`
  （修复提交 `5dfc229` + release 重建 `d08a4a2`/`ad4c7c0`；release zip 63 文件，
  SHA-256 `122af690…b15`，审查员实测与简报一致）
- 锚点：上一轮 `evidence/review/REVIEW_REPORT.md`（VERDICT FIX，3 P1 + 13 P2）、
  `PROJECT_BOOK.md` FR-04/FR-05/FR-09、§9.4、§12、`SPEC_FREEZE.md` A1–A15
- 审查员未参与实现与修复；本报告为仅有写入，未改源码/测试，未 commit。
  探针脚本在 `~/workspace/p061-establishment/tmp/r2_probe.py` 等，未入仓。

## VERDICT: PASS

无 P0、无 P1。上一轮 3 项 P1 逐项复现探针均已翻转（见下）；新发现 1 项 P2
（verify `--self-test` 未捕获异常崩溃，仍 fail-closed，不产生假 PASS）。
P2 不阻塞 PASS，但建议 T014 前顺手修掉自测崩溃，免得终审包证据引用它时翻车。

## 复跑结果（cwd 仓库根，`TMPDIR=~/workspace/p061-establishment/tmp`，`~/.local/bin/uv run`）

| 命令 | exit | 结果 |
|---|---|---|
| `ruff check .` | 0 | All checks passed |
| `mypy src` | 0 | Success，19 source files |
| `mypy src scripts`（加跑，上一轮 11 错） | 0 | Success，22 source files（P2-8 类型面已修） |
| `pytest -q` | 0 | **313 passed**，23.13s |
| `python scripts/verify_release.py` | 0 | VERIFY PASS（manifest/disk/spec literals） |
| `python scripts/verify_release.py --self-test` | **1** | pristine PASS 后在篡改腿崩溃：`zlib.error` 未捕获（新 P2，见下） |
| verify 截断副本（审查员自备，`--release-dir`） | 1 | VERIFY FAIL，4 problems，干净报错 |
| verify `../` traversal 副本（审查员自备） | 1 | VERIFY FAIL，6 problems，含 `zip contains unsafe path ('..' path component)`；无文件写出 staging |
| `python scripts/benchmark_audit.py --output-dir <tmp>` | 0 | OVERALL PASS；typical median 0.656s / **P95 0.867s**；stress_dense median 0.749s / **P95 0.888s**（各 10,000 detections，限 5s，A6 成立） |
| `celllineage audit <tmp csv> --output <tmp>` | 0 | stdout 打印 `input_file_sha256=33151639…`，与报告 `run_metadata.input_file_sha256` 一致，与顶层 normalized `input_sha256=faa9636f…` 明确区分（P2-7 已修） |

## P1 逐项复现结论

### P1-1 时间逆序 — 已修复 ✅

审查员探针（与上一轮同构造）：

- ① 单轨 frames 0–9、timestamps 9→0、x=frame：现报 **9 条
  `TIME.TIMESTAMP_REVERSAL/ERROR`**（逐相邻对 (0,1)…(8,9)），外加 1 条
  UNASSESSED。上一轮只有 UNASSESSED。
- ② 中段 dip（ts 0,1,2,3,2,5,…）：现报 `TIME.TIMESTAMP_REVERSAL/ERROR (3,4)`。
  残留：仍附带一条 `MOTION.OUTLIER WARN (4,5)`（timestamp dt 基下速度比触发），
  逆序本身已明确报告，该 WARN 不再是误导性唯一信号，记 P2 残留即可。
- ③ 重复时间（ts …,2,2,… 跨帧）：`TIME.TIMESTAMP_REVERSAL/WARN (2,3)`，
  与 RULE_CATALOG「decrease=ERROR、repeat=WARN（粗时钟分辨率）」一致；
  缺 timestamp 的行跳过不臆测（文档与实现一致）。
- generator/oracle 同步：`time_gap` 类 70 = internal_gap 23 + gap_after_division
  23 + **timestamp_reversal 24**（dev 18 / holdout 6，两 split 都有）；
  oracle 独立扫描期望 `TIME.TIMESTAMP_REVERSAL` 并纳入 hard exact-match
  rule 集（metrics `hard_invariants.rule_ids` 含之）。FR-05 与 §12.1
  「时间断裂/逆序」定义现已完整，不再是测窄形态。

### P1-2 UNDETERMINED abstention 范围 — 已修复 ✅（扩范围 + 收窄宣称双路并行）

- ① 远距离历史不足 pair（相距 100 平行、frame 0 同起）：仍无 swap issue
  （仅两条 UNASSESSED）——但 README Honest boundaries 与
  `docs/LIMITATIONS.md` 现已明文限定：远距离、无相遇/接近/swap 改善的 pair
  静默是**范围决定**，且「该静默不宣称无签名交换未发生」；上一轮
  「those cases are reported UNDETERMINED」的无限定句已改为带条件表述。
  这正是上一轮给出的第二条修复路线，且同时走了第一条（见 ②③）。
- ② division 子轨交叉（父轨 0–4 `division_complete`、两子轨 5–14 交叉、
  min distance ratio ≈0.45）：现报
  `MOTION.PAIRWISE_ID_SWAP_CANDIDATE/UNDETERMINED (C,D) (8,9)`。
  上一轮无 WARN 无 UNDETERMINED。division/fusion 上下文（同胞、父子共存、
  fusion 共亲）+ 接近（≤1 mean step）或任一正改善即 abstain，
  `rules_motion.py` docstring 与 LIMITATIONS 均有明文。
- ③ 历史不足相遇（frame 0 即接近、ratio≈0.64）：现报 UNDETERMINED (0,1)。
- §9.4 字面「观测不足/相遇/分裂/融合未建模 → UNDETERMINED」现由
  close encounter（≤0.35）、ambiguous improvement、insufficient-history
  approach（≤1.0）、division/fusion context 四条覆盖；唯一不 abstain 的是
  无任何相遇/接近/改善签名的远距离 pair，已在对外文档中显式划界。
  协调员/规格方宜知悉此划界已写入 README/LIMITATIONS（等效规格变更记录），
  终审时如实呈现即可。

### P1-3 UI 点击节点/边定位 — 已修复 ✅（函数级 + AppTest；真实浏览器未验）

- `lineage_view.py` 每条 trace（节点 lane、父子边、缺失父 stub）带
  `customdata`（`["node",seq,track]` / `["edge",seq,parent,child]`），
  边有中点 marker 作点击靶；`st.plotly_chart(..., on_select="rerun",
  selection_mode="points")`（实测 streamlit 1.69.0 支持）；
  `resolve_plotly_selection` 把点击映射到触及该节点/边的最严重 issue
  （边优先双端 issue），无 issue 时定位 inspector 轨道；app 侧有
  pending-click + signature guard 防 rerun 循环。
- 审查员函数级探针：自备 fixture 图 3 条 trace customdata 齐全；
  点边 P→C、点节点 P、点节点 C 均解析到对应 issue
  （`STRUCT.DIVISION_COUNT`）；空/畸形 selection 返回 None。
- 仓内 AppTest（`test_app_lineage_click_locates_issue_with_apptest`，
  313 tests 内通过）以 session-state 注入 streamlit 1.69 的 selection
  形状模拟点击 rerun：无 issue 节点移 inspector、有 ERROR 节点定位
  selector+inspector、clean 边定位子轨、持久 selection 不重触发。
- **如实标注**：审查员无真实浏览器手段，未做真人点击验证；证据为
  函数级 + AppTest 注入。FR-04「点击节点/边能定位对应 issue」与
  A9「点选异常边」在实现与测试层面成立，浏览器实点留待 T014/终审
  或 Sam 侧冒烟。

## 门禁定义复核（§12.1/§12.2、A2–A5）

- 四类定义：`duplicate`（重复 ID/同帧重复）、`parent_division`
  （错误 parent/division）、`time_gap`（时间断裂/**逆序**，含新
  `timestamp_reversal` subtype）、`observable_swap`（可观测 pairwise
  ID swap）——与 §12.1 四类逐项对应，time 类不再缺逆序半边。
  类别总量与 split 不变：500 fixtures，dev 400 / holdout 100；
  holdout 四类 n = 15/19/16/17，clean 26，unobservable 7。
- evidence `week1-metrics.json`：holdout macro-F1 **1.0**（四类 P/R/F1
  各 1.0，A2 ≥0.95 ✅）；clean FPR **0/26**（A3 ✅）；hard exact
  **500/500**（rule_id/track_ids/frame_range/severity 四字段，含
  TIMESTAMP_REVERSAL，A4 ✅）；abstention holdout **7/7**、overall
  50/50（A5 ✅）；determinism 24/24；unexplained extra flagged 为空。
- 审查员独立复算（自写脚本，严于门禁评分：observable 要求真 pairwise
  WARN、time 要求 subtype 对应 rule、clean 要求零 ERROR/WARN、
  unobservable 要求有 UNDETERMINED 且零 flagged）：500/500 全中——
  dev/holdout 各类别无一 MISS（holdout reversal 6/6、gap 10/10、
  observable pairwise 17/17、clean 26/26 干净、abstain 7/7）。
  数字不是评分定义凑出来的。
- 残留（上一轮 P2-1/P2-13，未恶化）：类别级评分仍宽于 exact
  （MOTION.OUTLIER 理论上可计 observable TP，本轮复算证实实际全是
  pairwise）；oracle 仍无 `division_partial` 错误计数期望（产品行为有
  unit test）；holdout 独立性仍只能靠声明+margin 一致性，粗粒度 git
  历史无法完全证明。均维持 P2。

## P2 抽查（任务清单逐项）

| 项 | 结论 |
|---|---|
| ID verbatim（P2-2） | ✅ 已修。探针 `"001"/"1"/"1.0"/"+1"/"1e3"/"9007199254740993"/"…992"` 现为 7 个不同 track_id 与 source_node_id，逐字保留、无碰撞无精度丢失 |
| 重复映射报错（P2-3①） | ✅ 已修。x、y 同映射源列 `"x"` 现抛 `ValueError: One source column may not feed several canonical fields…`，不再静默对角坐标 |
| VALIDATION 见证（P2-4） | ✅ 已修。`ILLEGAL_FRAME`/`NON_FINITE_COORDINATE` evidence 现含 `observed`/`threshold`（另 column/source_rows/value），limitations 非空，与 RULE_CATALOG 宣称一致 |
| validate fail-closed（P2-5） | ✅ 已修。上一轮篡改探针（删 report_hash + summary 全改 99999）现报 7 条错误（missing report_hash + 逐项 recount 不符）；重复 graph 节点、start_frame>end_frame 均被拒且 hash 不符亦报；pristine 仍 `[]` |
| CSV 公式注入（P2-6） | ✅ 已修。track_id `=2+5+cmd\|'…` 在 issues.csv 的 track_ids 单元格现带 `'` 前缀（`'=2+5…`）；issue_id 单元格以 sequence 前缀开头、evidence 为 JSON，均非公式首字符 |
| CLI 字段名（P2-7） | ✅ 已修（见复跑表）。stdout `input_file_sha256=` = 原始文件 SHA，顶层 `input_sha256` = normalized 哈希，README 已区分 |
| verify `../` 拒绝（P2-8） | ✅ 已修。审查员自备 traversal bundle 被拒（unsafe path 明文），截断 bundle 干净 FAIL；mypy scripts 面亦清零。**但** `--self-test` 本身崩溃，见新 P2 |

未抽查的上一轮 P2（P2-3②③ 单位标签、P2-10 materiality gate、
P2-11 隐私扫描面、P2-12 UI 细节）本轮未复验，按原分级维持 P2；
修复提交 stat 显示 LIMITATIONS/RULE_CATALOG/README 大幅改写，
宣称面大概率收窄，但审查员不为未验项背书。

## 新发现

### P2（新）verify `--self-test` 在篡改腿未捕获 `zlib.error` 崩溃

- 复现：`python scripts/verify_release.py --self-test`（HEAD `ad4c7c0`）
  pristine PASS 后，篡改副本（zip 中点字节翻转）使
  `verify()` 内 `archive.testzip()`（verify_release.py:411）抛
  `zlib.error: invalid distance too far back`，未被捕获
  （只 catch 了开包的 `BadZipFile` 与逐条目读的异常），traceback
  exit 1，截断与 traversal 两腿在自测内根本没跑到。上一轮 zip 上
  同一自测是干净 PASS 的——新 zip（63 文件、含 uv.lock）中点字节
  落点不同，暴露了这个洞；313 tests 里无用例调用 `self_test()`，
  故全绿也测不出来。
- 影响定级：对真实篡改 bundle 跑 verify 本体同样会 traceback 而非
  干净 VERIFY FAIL 列表——但 exit 非零，**fail-closed 不破、无假
  PASS**，A14 字面（篡改/截断必 FAIL）仍成立，故 P2 非 P1。
  风险在证据面：T014 若引用 `--self-test` 输出作终审证据会当场翻车。
- 修复方向（一行级）：`testzip()` 包进
  `except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError)`
  转成 problem 条目；并给 `self_test()` 加一个 unit test。

### P2（残留/时效）evidence 标注

- `week1-metrics.json` 的 `commit` 字段为 `ffb30b5`（修复前 HEAD，
  生成时工作树 dirty，week1-gate.txt 明示）——数字已由审查员在
  HEAD 独立复算成立，属 provenance 标注滞后，非数字问题。
- `evidence/test-logs/full-suite.txt` 仍为 `03025d1`/241 tests 的旧
  记录（现 313）；week1-gate.txt 已更新至 313。T014 打包前刷新即可。
- 中段 timestamp dip 附带 MOTION WARN（见 P1-1②），语义可辩护，
  记录在案。

## 已知限制（审查本身）

- UI 点击未做真实浏览器验证（函数级 + AppTest 注入，见 P1-3）。
- 未做真实显微数据验证（规格排除）；benchmark 仅本 VM。
- 上一轮 P2 中未列入本轮抽查清单者未复验（见上表注）。
- holdout 独立性不可从仓库完全证明（P2-13 维持）。
