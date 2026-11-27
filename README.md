# 随堂测错题补答 API（FastAPI + SQLite + Docker Compose）

随堂测收卷后发现一道单选题有误，老师让全班只补这一题。本服务覆盖：
老师录入逐题原分 → 同一题位反复发布新版本补题（各设题分/截止时间）→
学生领题（每次重新打乱选项、发领题号、顺序落库）→ 凭领题号交答并按当次顺序判分 →
查分（其余题保留原分，补题按现版计分；截止前“待补”，超时计零）。

**v1.1 新增「正确项放首位还是末位」配对对照试排版**：提交 1～30 对学号（每人只进一对）→
每对打乱其余选项，做“正确项在首位”和“交换首末后正确项在末位”两份试卷并随机分给两人 →
顺序与稳定领题号落库，**重领、重启都不变**；试排版**只向名单内发放**；**过了截止时间才出结果**，
**换题后仍可按旧版本查询**；列出首位组/末位组各自的**名单人数、已答人数、答对人数**，并以
**名单人数为分母**、按**首份有效答案**计算“首位组−末位组”正确率的**差值区间**（缺答可对可错，
取所有可能差值的最小/最大值）。详见[第三节](#三新功能首位--末位配对对照试排版本次新增)。

- Swagger 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>

---

## 一、最快开始

### 方式 A：Docker Compose（推荐）

```bash
docker compose up --build
# 启动后打开 http://localhost:8000/docs
```

`docker-compose.yml` 把 SQLite 文件放在命名卷 `makeup-data`（容器内 `/data/makeup.db`），
容器重启/重建数据不丢；并通过 `MAKEUP_SEED_DEMO=1` 在首次启动时写入一个示例班：

- 学生 `S001 张三`、`S002 李四`、`S003 王五`、`S004 赵六`
- 5 道题，每题原满分 2 分，以及四人的逐题原分
- 第 3 题（`slot=3`）补题 **v1**：`list/dict/set/tuple`，正确项 tuple，题分 5，截止时间为启动后 3 小时
- **对照试排版演示（复用 `S001～S004`，不新增学生，因此经典 slot=3 人数统计不变）**：
  - `PT-DEMO-LIVE`（独立题位 8，截止 +2 小时，尚无作答）：2 对 `[S001,S002] [S003,S004]`，
    固定随机种子，启动后可直接在 `/docs` 演示**重领同序**与**缺答**；当前种子下
    `S001/S004` 拿首位卷、`S002/S003` 拿末位卷；
  - `PT-DEMO-DONE`（独立题位 9，截止时间在过去，已种入 3 份作答、1 人缺答）：
    启动后立即可查两组计数与差值区间 **[-0.5, 0]**。
  - 注意题位 8/9 仅用于新功能演示；无 slot 参数且系统存在多个题位时，沿用原规则返回
    `SLOT_REQUIRED`，显式带 `slot=3/8/9` 即可。

> 正式使用请把 compose 里的 `MAKEUP_SEED_DEMO` 改为 `"0"`。

### 方式 B：本地 Python 虚拟环境

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

# 可选：带示例数据
export MAKEUP_SEED_DEMO=1
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `MAKEUP_DB_PATH` | `./data/makeup.db` | SQLite 文件路径；Compose 中为 `/data/makeup.db` |
| `MAKEUP_SEED_DEMO` | `0` | 为 `1` 且库为空时写入示例班 |

---

## 二、在 /docs 上演示补答与查分（约 3 分钟）

示例数据已随 Compose/种子启动。打开 <http://localhost:8000/docs>，所有请求体都带示例，
点 **Try it out → Execute** 即可。

1. **看全班待补**：`GET /api/teacher/scores?slot=3`
   → `summary.pending_makeup = 4`，每个学生补题状态都是“待补”。

2. **学生领题**：`POST /api/makeup/claims`

   ```json
   { "student_id": "S001", "slot": 3 }
   ```

   返回新的 `claim_no`（如 `CLM-43809CF4C853`）和**本次**打乱后的 `A/B/C/D` 选项。
   多领几次会看到选项顺序变化。

3. **（老师核查当次正确字母）**：`GET /api/teacher/claims/{claim_no}`
   → 返回该领题号持久化的 `issued_options` 与 `correct_letter`。
   判分只认这个领题号对应的顺序，而不是选项文本的固定字母。

4. **交答**：`POST /api/makeup/submissions`

   ```json
   { "claim_no": "CLM-43809CF4C853", "letter": "B" }
   ```

   → `201`，返回对错、得分，以及 `correct_letter_for_that_claim`。
   - 同一学生同一版本再交：`409 ALREADY_SUBMITTED`，只保留首份；
   - 字母超出本次范围（如 4 个选项交 `E`）：`400 INVALID_LETTER`，**不写入、不占用**首份资格；
   - 换一个领题号再交同样 `409`（唯一性按 `(version_id, student_id)`，与领题号无关）。

5. **个人查分**：`GET /api/students/S001/score?slot=3`
   - `items[]`：第 1/2/4/5 题保留录入的原分并计入总分；
   - 第 3 题保留原始得分痕迹（`counted_in_total=false`），由 `makeup` 现版结果替换；
   - `other_questions_score` + 补题得分 = `total_score`。

6. **老师换题（发新版本）**：`POST /api/teacher/makeup-versions`

   ```json
   {
     "slot": 3,
     "stem": "哪个是内存数据库？",
     "options": ["Redis", "MySQL", "SQLite", "MongoDB"],
     "correct_index": 2,
     "score": 8.0,
     "deadline": "2026-11-27T18:00:00+08:00"
   }
   ```

   → 返回 `version: 2`。同一 `slot` 每 POST 一次就递增一个版本，题分、截止时间各自独立。

7. **旧版交答被退回**：仍用第 4 步的旧 `claim_no` 调 `POST /api/makeup/submissions`
   → `409 VERSION_SUPERSEDED`，并在 `detail.archived_answer` 里带回该生已留档的旧答。
   `GET /api/teacher/answers?slot=3` 仍可查到全部旧版作答。

8. **新版补答与查分**：重新 `POST /api/makeup/claims` → 交答 → 查分，补题按 v2 的 8 分计分。

9. **截止与计零**：再发一个 `deadline` 为当前时间 +10 秒的新版本，等待 10 秒后：
   - 截止前未答：`makeup.status = pending_makeup`、`status_label = 待补`、`earned_score = null`、`score_final = false`；
   - 截止后：`status = zero_after_deadline`、`earned_score = 0`、`final_score` 落定；
   - 截止后交答/领题：`409 DEADLINE_PASSED`。

---

## 三、新功能：首位 / 末位配对对照试排版（本次新增）

要验证“正确选项放首位还是末位，补答表现差多少”。下面流程全部可在 <http://localhost:8000/docs>
的 **`5-老师-首位末位对照` / `6-学生-对照试排版`** 分组里 Try it out。

### 3.1 启动后先看一个已截止的完整结果（无需等待）

Compose/种子启动后直接：

```bash
curl -s http://localhost:8000/api/teacher/position-trials/PT-DEMO-DONE/results
```

返回（节选）：

```json
{
  "trial_no": "PT-DEMO-DONE",
  "released": true,
  "group_summaries": [
    {"group": "first", "group_label": "首位组", "roster_count": 2, "answered_count": 2, "correct_count": 1},
    {"group": "last",  "group_label": "末位组", "roster_count": 2, "answered_count": 1, "correct_count": 1}
  ],
  "interval": {
    "min": -0.5, "max": 0.0,
    "min_percent": -50.0, "max_percent": 0.0,
    "integer_bounds": {"denominator": 2, "min_numerator": -1, "max_numerator": 0,
      "formula_min": "(1 - 1 - 1) / 2", "formula_max": "(1 - 1 + 0) / 2"}
  }
}
```

语义：首位组 2 人全答、1 人答对；末位组 1 答 1 对、1 人缺答。以**名单人数 2 为分母**，
缺答者可对可错，所以首位−末位的差值区间是 **[-0.5, 0]**。

### 3.2 在 /docs 演示“重领顺序不变”和“缺答”（用 PT-DEMO-LIVE）

种子里的 `PT-DEMO-LIVE` 有两对：`S001/S002`、`S003/S004`（固定随机种子，实际分组以
`GET /api/teacher/position-trials/PT-DEMO-LIVE` 返回为准；当前种子下 **S001、S004 拿首位卷，
S002、S003 拿末位卷**）。

1. **学生 S001 领题**：`POST /api/makeup/claims`

   ```json
   { "student_id": "S001", "slot": 8 }
   ```

   → `201`，`order_stable=true`，首位卷第一个选项就是正确项（本例为 `tuple`，正确字母 `A`），
   并得到固定 `claim_no`。

2. **再领一次（或用 `POST /api/position-trials/claims`）**：同样请求再发一次
   → 仍是 `201`，会按系统惯例生成一个**新的 `CLM-` 领题号**，但逐选项文本顺序与第一次
   **完全一致**（`order_stable=true`、`reclaimed=true`）；响应里的 `first_claim_no`
   恒为第一次领取的稳定领题号，老师详情中的 `claim_no` 也保存它。
   容器重启后再领仍然顺序不变：固定顺序在 SQLite
   （`position_trial_members.order_json`，首领题号在 `claim_no`）。

3. **名单外学生被拦**：用不在名单内的 `S999` 请求 `slot=8`
   → `403 NOT_IN_TRIAL_ROSTER`（“试排版只向名单内发放”）。而 `S001` 在 **slot=3**
   的经典补答流程仍是普通随机打乱，互不影响。

4. **制造已答 / 答错 / 缺答**：到
   `GET /api/teacher/position-trials/PT-DEMO-LIVE` 查某人的 `correct_letter`，然后用
   `POST /api/makeup/submissions` 交答（判分、首份唯一、无效字母不占资格等规则与普通补答一致）。
   只给其中一两人交答，其余人不交，即形成“缺答”。

5. **截止前结果不出**：

   ```bash
   curl -i http://localhost:8000/api/teacher/position-trials/PT-DEMO-LIVE/results
   # HTTP/1.1 409  code=RESULTS_NOT_RELEASED，detail.retry_after_seconds 倒计时，
   # detail.preview 只给两组 roster_count，answered/correct 为 null
   ```

   若希望截止前也拿到 `200` 的锁定包：
   `GET .../PT-DEMO-LIVE/report`（或 `/results?lenient=true`）→ `released=false`、`interval=null`。

6. **想看真实区间又不想等 2 小时**：按 3.3 新建一个截止时间为十几秒后的试排版，答几份后等待即可。

### 3.3 老师正式发题：一次提交题面 + 1～30 对学号

`POST /api/teacher/position-trials`（请求体在 `/docs` 带示例）。它会先建一个补题新版本，
再布配对试排版：

```json
{
  "slot": 3,
  "title": "第3题：正确项首位 vs 末位",
  "stem": "下列哪个是 Python 中的不可变类型？",
  "options": ["list", "dict", "set", "tuple"],
  "correct_index": 3,
  "score": 5.0,
  "deadline": "2026-11-28T18:00:00+08:00",
  "pairs": [["S001", "S002"], ["S003", "S004"]]
}
```

也支持：

- 配对对象写法：`"pairs": [{"student_id_a":"S001","student_id_b":"S002"}]`
  （兼容 `a/b`、`first/second`、`students:[...]` 等键名），或映射 `{"S001":"S002"}`；
- 先 `POST /api/teacher/makeup-versions` 建好版本，再
  `POST /api/teacher/makeup-versions/{version_id}/position-trial` 挂 pairs，
  或直接 `POST /api/teacher/position-trials` 传 `{"version_id": 12, "pairs": [...]}`；
- 不确定怎么配时，先 `GET /api/teacher/pair-suggestions?slot=3` 按该题**原分相近**排序相邻配对，
  返回的 `pairs_compact` 可直接粘进 `pairs`；也可在发题时传 `"auto_pair": true` 自动配对；
- 可选 `"seed": "任意字符串"` 让随机分组可复现；不传则用 `SystemRandom` 真随机。

校验（统一 `{"detail":{"code",...}}` 错误体）：

| 情况 | HTTP / code |
| --- | --- |
| pairs 为空 / 不是数组 | `400 PAIRS_REQUIRED`（或缺字段 `422`） |
| 超过 30 对 | `400 TOO_MANY_PAIRS` |
| 某人跨对重复 | `400 STUDENT_DUPLICATED_ACROSS_PAIRS`（带两个 pair 序号） |
| 同一对两个号相同 | `400 SAME_STUDENT_IN_PAIR` |
| 每对不是恰好 2 人 | `400 PAIR_MUST_HAVE_TWO_STUDENTS` |
| 该补题版本已有试排版 | `409 TRIAL_ALREADY_EXISTS` |
| 名单外领题/看卷 | `403 NOT_IN_TRIAL_ROSTER` |
| 截止前取正式结果 | `409 RESULTS_NOT_RELEASED` |

### 3.4 两份试卷是怎么构造的（可逐对核对）

对每一对，设正确项 id 为 `C`，其余干扰项 `R=[r1..rk]`：

1. 独立真随机打乱 `R`；
2. **首位卷**顺序 = `[C] + shuffle(R)`，正确项必为第一个字母（4 选项时即 `A`）；
3. **末位卷** = 首位卷**交换首末**：`[rk, r1, …, r{k-1}, C]`，正确项必在末字母（4 选项时即 `D`），
   两份的中段顺序完全相同；
4. 每对再随机决定两名学生谁拿首位卷、谁拿末位卷。

`GET /api/teacher/position-trials/{id或PT编号}` 的每个 pair 都带
`first_position / last_position`（含完整 `issued_options`、`correct_letter`、稳定 `claim_no`）
以及布尔字段 `first_last_swap_relation_ok`，可直接核对上述构造。学生端试卷不回传
`group_code/correct_letter`，避免提前泄露正确位置。

### 3.5 统计口径与差值区间（严格按需求）

- 两组各有 N=名单人数（=对数，每组每对恰好 1 人）；
- “已答/答对”只统计 `answers` 中 `UNIQUE(version_id, student_id)` 的那一行，即**首份有效答案**
  （越界字母等无效提交不写行；重复提交 `409 ALREADY_SUBMITTED`）；
- 记首位组 `c₁` 对、`a₁` 答，末位组 `c₂` 对、`a₂` 答，缺答 `mᵢ=N-aᵢ`。
  一律以**名单人数 N 为分母**：
  - 首位组正确率可落在 `[c₁/N, (c₁+m₁)/N]`；
  - 末位组正确率可落在 `[c₂/N, (c₂+m₂)/N]`；
  - **Δ = 首位 − 末位**，故

```text
Δ_min =  c₁/N − (c₂+m₂)/N = (c₁−c₂−m₂)/N     （首位缺答全错、末位缺答全对）
Δ_max = (c₁+m₁)/N − c₂/N = (c₁−c₂+m₁)/N     （首位缺答全对、末位缺答全错）
```

返回中同时给小数（完整精度）、百分比（2 位小数）、`integer_bounds` 整数分子与公式串，
以及 `group_summaries`（每组的 `roster_count / answered_count / correct_count`，并附
`name_list_count / answer_count` 等同义键）。E2E 还会独立暴力枚举“每个缺答对/错”的全部组合，
验证接口的 min/max 正是所有可能差值的极值。

### 3.6 换题后按旧版查

老师再 `POST /api/teacher/makeup-versions` 给同一 `slot` 发新版本后：

- 旧试排版的名单、固定顺序、旧答全部保留；旧领题号提交按既有规则
  `409 VERSION_SUPERSEDED`；
- `GET /api/teacher/position-trials/by-version/{旧version_id}/results`
  （或 `GET /api/teacher/makeup-versions/{旧version_id}/position-results`）
  仍返回该旧版的两组计数与区间；截止闸门仍按旧版自己的 deadline；
- `GET /api/teacher/position-trials?slot=3` / `?version_id=` 可列全部轮次。

### 3.7 新接口速览与命名别名

| 方法 & 路径 | 角色 | 说明 |
| --- | --- | --- |
| `POST /api/teacher/position-trials` | 老师 | 一次发新版本题面 + 1~30 对名单（或传 `version_id` 挂旧版本） |
| `GET /api/teacher/position-trials` | 老师 | 试排版列表，可按 `slot/version_id` 过滤 |
| `GET /api/teacher/position-trials/{trial_ref}` | 老师 | 详情：配对/分组/固定顺序/稳定领题号/交换关系（`trial_ref` 支持数字 id 或 `PT-xxxx`） |
| `GET /api/teacher/position-trials/{trial_ref}/results` | 老师 | **正式结果**：截止后 200；未截止 409 `RESULTS_NOT_RELEASED`；`?lenient=true` 返回 200 锁定包 |
| `GET /api/teacher/position-trials/{trial_ref}/report` | 老师 | 同上但始终 200，未截止 `released=false`、计数/区间为 null |
| `GET /api/teacher/position-trials/results?...` | 老师 | 用 `trial_id/trial_no/version_id/slot` 取结果的集合级入口 |
| `GET /api/teacher/position-trials/by-version/{version_id}/results` `/report` | 老师 | **换题后按旧版本查** |
| `POST /api/teacher/makeup-versions/{version_id}/position-trial` | 老师 | 把 pairs 挂到已有版本 |
| `GET …/makeup-versions/{version_id}/position-trial` / `position-results` | 老师 | 版本嵌套版详情/结果 |
| `GET /api/teacher/pair-suggestions?slot=` | 老师 | 按原分相近推荐相邻配对，`pairs_compact` 可直接提交 |
| `GET /api/teacher/position-stats?...` | 老师 | 按 id/编号/version_id/slot 取结果 |
| `POST /api/position-trials/claims` | 学生 | 领自己的固定试排版（每次新发领题号但顺序不变，`first_claim_no` 稳定；名单外 403） |
| `POST /api/position-trials/submissions` | 学生 | 凭 `claim_no+letter` 交答，与 `/api/makeup/submissions` 同一判分/首份唯一逻辑 |
| `POST /api/position-trials/{trial_ref}/submit` | 学生 | 直接用 `{student_id, letter}` 交答；可省略 `claim_no`（自动取最新领题号，没领过自动领），名单外 403 |
| `GET /api/position-trials/{trial_ref}/paper?student_id=` | 学生 | 只读查看固定试卷（不泄露分组） |
| `GET /api/students/{student_id}/position-trial-paper?slot=` | 学生 | 按 slot 查自己的固定试卷 |
| `POST /api/makeup/claims`（旧接口增强） | 学生 | 当前版本若是试排版：名单内永远返回同一固定顺序（每次仍发新领题号/201，`first_claim_no` 恒定），名单外 403；普通版本行为不变（每次真随机打乱） |

为兼容常见命名，同一组老师接口还挂在隐藏别名前缀下（功能完全相同）：
`/api/teacher/position-experiments`、`/api/teacher/position-experiment`、
`/api/teacher/position-trial`、`/api/teacher/ab-trials`、`/api/teacher/ab-test(s)`、
`/api/teacher/pair-trials`、`/api/teacher/paired-trials`、
`/api/teacher/option-position-trials`、`/api/teacher/trials`、`/api/teacher/experiments`、
`/api/trials`；学生别名前缀 `/api/trials`、`/api/position-experiments`、`/api/ab-trials`
（如 `POST /api/trials/claims`）。另有 `GET /api/teacher/trial-results` 别名。

---

## 四、API 一览

> **首位/末位对照试排版的完整接口表见 [3.7 节](#37-新接口速览与命名别名)**
> （`/api/teacher/position-trials...`、`/api/position-trials/claims`、配对建议、旧版本结果等）。
> 下表为基础补答接口。

| 方法 & 路径 | 角色 | 说明 |
| --- | --- | --- |
| `GET /health` | 系统 | 健康检查 + SQLite 路径 |
| `PUT /api/teacher/original-scores` | 老师 | 一次录入题面满分与全班逐题原分（upsert） |
| `GET /api/teacher/original-scores` | 老师 | 查看逐题原分 |
| `POST /api/teacher/students` / `GET /api/teacher/students` | 老师 | 名册批量 upsert / 列表（领题也会自动建档） |
| `POST /api/teacher/makeup-versions` | 老师 | 发布补题新版本（同 slot 反复换题，单设题分/截止） |
| `GET /api/teacher/makeup-versions?slot=` | 老师 | 版本列表（含 `is_current`、`answer_count`） |
| `GET /api/teacher/makeup-versions/{id}` | 老师 | 版本详情（含规范选项 id、正确项） |
| `GET /api/teacher/claims/{claim_no}` | 老师 | 核查某次领题的持久化顺序与当次正确字母 |
| `GET /api/teacher/answers?slot=&version_id=` | 老师 | 全部作答留档（含已下线旧版） |
| `GET /api/teacher/scores?slot=` | 老师 | 全班查分表 + 待补/答对/答错/计零统计 |
| `POST /api/makeup/claims` | 学生 | 领题：打乱选项、生成领题号、顺序落库 |
| `POST /api/makeup/submissions` | 学生 | 凭领题号 + 字母交答，按当次顺序判分 |
| `GET /api/students/{sid}/score?slot=` | 学生 | 个人查分（原分保留 + 现版补题 + 状态） |
| `GET /api/students/{sid}/makeup-archive?slot=` | 学生 | 各版本领题/作答档案（含旧版） |

统一错误结构：`{"detail": {"code": "...", "message": "..."}}`，主要错误码：

- `CLAIM_NOT_FOUND` (404)：领题号不存在
- `INVALID_LETTER` (400)：字母不在当次发出的 A–X 范围内
- `ALREADY_SUBMITTED` (409)：本版已有首份有效答案
- `VERSION_SUPERSEDED` (409)：该版本已被新版替换，旧版提交退回
- `DEADLINE_PASSED` (409)：已过本版截止时间
- `NOT_IN_TRIAL_ROSTER` (403)：当前版本是对照试排版，而该学号不在配对名单内
- `RESULTS_NOT_RELEASED` (409)：试排版尚未过截止时间，结果不公布
- `TRIAL_NOT_FOUND` / `TRIAL_NOT_FOUND_FOR_VERSION` (404)、`TRIAL_ALREADY_EXISTS` (409)
- `PAIRS_REQUIRED` / `TOO_MANY_PAIRS` / `STUDENT_DUPLICATED_ACROSS_PAIRS` /
  `SAME_STUDENT_IN_PAIR` / `PAIR_MUST_HAVE_TWO_STUDENTS` (400)
- `STUDENT_NOT_FOUND` / `NO_MAKEUP_QUESTION` / `SLOT_REQUIRED` 等

---

## 五、需求 → 实现对照（基础补答）

### 5.1 首位 / 末位对照试排版（本次需求）

| 题目要求 | 实现方式 |
| --- | --- |
| 提交 1～30 对学号 | `trials.normalize_pairs` 强制 1≤len(pairs)≤30，超限 `400 TOO_MANY_PAIRS`；E2E 实测 31 对被拒、30 对（60 人）成功 |
| 每人只进一对 | 同一名单内全局学号查重，`400 STUDENT_DUPLICATED_ACROSS_PAIRS`；同对同人 `400 SAME_STUDENT_IN_PAIR`；库层 `UNIQUE(trial_id, student_id)` 兜底 |
| 原分相近先配好 | `GET /api/teacher/pair-suggestions?slot=` 按 `original_scores` 排序相邻配对并给分差，`pairs_compact` 可直接提交；也支持发题时 `auto_pair=true` |
| 为每对打乱其余选项 | 每对独立 `SystemRandom.shuffle(干扰项 id)`，正确项不参与洗牌 |
| 正确项首位的一份 | `first_order=[correct_id]+shuffled_distractors`，正确字母恒为 `A`（两选项时也成立） |
| 交换首末得另一份 | `last_order=first_order` 后交换 `[0]` 与 `[-1]`，正确项恒在末字母；中段顺序不变。详情接口逐对回带 `first_last_swap_relation_ok` |
| 随机决定各拿哪一份 | 每对 `rng.choice([True,False])` 决定两名学生的组；默认 `SystemRandom`，可选 `seed` 复现 |
| 重领顺序不变 | 固定顺序存 `position_trial_members.order_json`；每次领取仍按原系统惯例发新 `CLM-` 领题号（恒 201），但所有领题号共用同一顺序，响应与 member 行另给恒定的 `first_claim_no`（首领题号） |
| 重启后顺序不变 | 顺序与稳定领题号只存 SQLite，不存内存；E2E 两次真实退出并以同一库重启后逐行比对 `order_json/claim_no` 不变 |
| 试排版只向名单内发放 | 通用 `POST /api/makeup/claims` 发现当前版本挂了 trial 时做名单校验，名单外 `403 NOT_IN_TRIAL_ROSTER`；专用领题、学生试卷接口同样拦截 |
| 过了截止时间才出结果 | `gated_report` 按服务器时间与 trial/版本 deadline 判定：未到点正式 `.../results` 返回 `409 RESULTS_NOT_RELEASED`（含倒计时与仅名单人数的 preview）；`.../report?lenient=true` 给 `released=false` 锁定包；到点才返回计数与区间 |
| 换题后仍可按旧版查 | trial 绑定不可变的 `version_id`；新增版本不改动 trial/member/answer 任何行；`.../by-version/{旧id}/results` 与版本嵌套接口永久可查，闸门仍按旧 deadline |
| 列出两组名单/已答/答对 | `group_summaries` 与 `groups.first/last` 均含 `roster_count / answered_count / correct_count`（及 wrong/missing/rate 与多个同义键） |
| 名单人数作分母 | 区间公式分母恒为每组 `roster_count`（=N=对数），不是 answered_count |
| 用首份有效答案 | 复用 `answers` 的 `UNIQUE(version_id,student_id)`；只有字母合法且未超截止的提交才行；重复 `409 ALREADY_SUBMITTED`，无效字母不写行 |
| 缺答可对可错，取所有可能差值 min/max | `Δmin=(c₁−c₂−m₂)/N`、`Δmax=(c₁−c₂+m₁)/N`，并给 `integer_bounds` 与公式串；E2E 暴力枚举全部缺答赋值核对极值 |
| Docker Compose 启动 + /docs 演示重领和缺答 | 无需新增容器/依赖，`app/` 整体 COPY；种子内置 `PT-DEMO-LIVE`（重领/缺答）与 `PT-DEMO-DONE`（已截止区间 [-0.5,0]）；Swagger 新增两个分组与带示例请求体 |

### 5.2 基础补答原有条目

| 题目要求 | 实现方式 |
| --- | --- |
| 老师录入逐题原分 | `PUT /api/teacher/original-scores`：`quiz_questions.full_score`（题面原满分）+ `original_scores.score`（每生每题原得分） |
| SQLite 保存原分、补题和作答 | 同一个 SQLite 文件，表 `quiz_questions / original_scores / makeup_versions / claims / answers / students` |
| 同一题位反复换题，每次新版本 | `makeup_versions(slot, version UNIQUE(slot,version))`，版本号自增，“现版”=`MAX(version)` |
| 单设题分和截止时间 | 每个版本行独立 `score`、`deadline` |
| 每次领题打乱选项、返回领题号 | `POST /api/makeup/claims` 用 `SystemRandom.shuffle`，生成 `CLM-xxxx` 领题号 |
| 按当次发出顺序判分，重启也一样 | 打乱后的选项 id 顺序存入 `claims.order_json`；交答时用它把字母映射回选项 id 再比对正确项。顺序在 SQLite，不在内存 |
| 每人每版只记截止前首份有效答案 | `answers` 上 `UNIQUE(version_id, student_id)` 兜底；仅“领题号有效 + 字母在当次范围内 + 未超截止”的提交才 INSERT；并发冲突也会转成 `ALREADY_SUBMITTED` |
| 新版生效后退回旧版提交 | 交答时校验该领题号的 `version_id` 是否仍是该 slot 的现版，否则 `409 VERSION_SUPERSEDED` |
| 已收旧答留档 | 换版不 UPDATE/DELETE 任何 `answers`；老师 `GET /api/teacher/answers`、师生档案接口均可查，退回响应也带回 `archived_answer` |
| 换题写入量与学生人数无关 | 换题只有一条 `INSERT INTO makeup_versions`（现版由最大版本号得出，无需批量改学生行）。E2E 用 46 名学生实测换版前后全表行数：仅 `makeup_versions +1` |
| 查分保留其余题原分 | 非补题位直接取 `original_scores.score` 并计入 `other_questions_score`；补题位原分仅留痕、不重复计入 |
| 补题按现版计分 | 查分只取当前 `MAX(version)` 对应的答案与该版 `score`；旧版答案进 `archived_makeup_answers`，不计入现版总分 |
| 截止前未答显示“待补” | `status=pending_makeup`、`status_label="待补"`、`earned_score=null`、`score_final=false` |
| 到点仍未答计零 | 按服务器当前时间与现版 `deadline` 动态判定 `zero_after_deadline`、`earned_score=0`，无需定时任务 |
| Docker Compose 启动 + /docs 演示 | `Dockerfile` + `docker-compose.yml`（命名卷持久化 `/data`、健康检查、8000 端口）；FastAPI 自带 `/docs` |

### 一个需要说明的语义取舍

规格同时要求“每人每**版**一份答案”“旧答留档”“补题按**现版**计分”。本实现据此把每个新版本视为
新一轮补答：查分只认真正的当前版本答案；只答过已下线旧版的学生，在新版下状态仍是“待补/计零”，
但其旧答完整保留在档案与老师留档接口中。如果业务上希望“旧版已答对就直接沿用、无需重做新版”，
只需调整 `build_score()` 中补题块的取数来源（改为该 slot 最新一份历史答案），存储层无需改动。

---

## 六、自动化实测

`scripts/run_e2e.py` 会启动**真实 uvicorn 子进程 + 临时 SQLite 文件**，跑完整业务闭环，
期间两次让进程真实退出并以同一个库文件重启，最后输出逐条 PASS/FAIL：

```bash
/home/node/venv-makeup/bin/python scripts/run_e2e.py
# 或任意已安装 fastapi/uvicorn 的 python：
python scripts/run_e2e.py
```

最近一次实测结果：**52 项检查全部通过**，覆盖：

- 原分批量录入与回查；
- 发版、领题打乱、顺序落库且多次领题出现不同排列/不同正确字母；
- 对/错判分、重复交答（同领题号 & 不同领题号）被拒且仅 1 行、越界字母不占首份资格；
- **第一次真实重启**后用重启前领题号交答，判分与落库顺序完全一致；
- 换 v2 后旧版提交 `VERSION_SUPERSEDED`（含旧答回带）、v1 的 4 份旧答留档、v2 按 8 分判分；
- 加到 46 名学生后换 v3，全表行数增量仅 `makeup_versions +1`；
- 截止前“待补”、截止后迟交/领题被拒、状态转计零、全班统计 `46 / 答对1 / 计零45`；
- **第二次真实重启**后分数、各版作答数（v1=4、v2=1、v3=1）、表行数、健康检查全部不变；
- `/docs` 与 `/openapi.json` 可访问且包含关键路径。

> 说明：运行脚本的沙箱环境禁止向子进程发送 kill 信号，因此测试专用 ASGI 包装
> `tests/support_app.py`（仅在 `MAKEUP_E2E_SHUTDOWN=1` 时多一个隐藏自退出钩子，
> 不进 `/docs`、不属于 `app.main:app` 生产入口）用“进程自退出”完成真实重启。

### 6.1 首位/末位对照试排版 E2E（本次新增，61 项）

```bash
python scripts/run_position_trial_e2e.py
```

它复用上面的真实 uvicorn + 临时 SQLite + 自退出重启脚手架，**最近一次实测 61 项全部通过**，
覆盖：

- 原分录入与“原分相近”配对建议；
- pairs 校验：缺 pairs、31 对 `TOO_MANY_PAIRS`、跨对重复、同对同人、单元素对；
  挂名单到已有版本、重复挂 `TRIAL_ALREADY_EXISTS`；
- 3 对试排版的首位 `A` / 末位 `D` 构造、交换首末关系逐对为真、随机分组两组各 3；
- 6 名学生“通用领题 → 再领一次 → 专用接口领”三次均 `201`：每次发不同的新 `CLM` 号，
  但三份选项顺序与发题落库顺序完全一致，且 `first_claim_no` 始终等于首领题号；
  落库 `member.claim_no` 即首领题号；
  名单外学生在通用/专用/试卷三个入口均 `403 NOT_IN_TRIAL_ROSTER`；学生试卷不泄露分组；
- 首份有效答案：对/错、错后再交对被 `ALREADY_SUBMITTED` 且首份不变、越界 `E` 不写行（计缺答）；
- 截止前 `/results` 409（含 preview 名单人数与倒计时）、`/report` 与 `lenient` 集合入口锁定；
- **第一次真实重启**后 `order_json/claim_no` 逐行不变、重启后重领为 201 新领题号但 `first_claim_no` 与选项顺序不变；
- 等待真实截止后：首位 `(名单3/已答3/对2)`、末位 `(3/1/1)`，区间 **[-1/3, +1/3]**、
  整数分子 -1/+1、百分比 -33.33%/33.33%，并由独立暴力枚举核对极值；
- **第二次真实重启**后按 `version_id` 取结果计数/区间不变；
- 换 v2 后旧 `version_id` 结果照旧、旧领题号提交 `VERSION_SUPERSEDED`、新版普通卷恢复发放；
- 30 对（60 人）边界成功；`/api/teacher/ab-trials`、`/api/trials/claims`、
  `position-experiments` 等别名冒烟；`auto_pair=true` 自动配对 3 对成功。

两个脚本合计 **113 项检查全部通过**（基础 52 + 新增 61）。

### 6.2 本次还做过的手工/HTTP 核验

- 用 `MAKEUP_SEED_DEMO=1` 生成全新库，真实 `uvicorn app.main:app`（及带自退出钩子的
  `tests.support_app:app`）起服务 curl 验证，全部符合预期：
  种子学生仍恰好 4 人、`GET /api/teacher/scores?slot=3` 仍为 `student_count=4 / pending=4`
  （新增演示在独立 slot 8/9，不污染经典流程）；
  `PT-DEMO-DONE/results` 立即给出两组 `(2,2,1)/(2,1,1)` 与区间 `[-0.5,0]`；
  `PT-DEMO-LIVE/results` 返回 `409 RESULTS_NOT_RELEASED`；
  `S001` 在 slot 8 两次领题均 `201`、领题号不同但 `first_claim_no` 相同且选项顺序一致、首位选项为 `tuple`；
  名单外 `S999` 领 slot 8 被 403；`S001` 在 slot 3 的经典随机领题不含 `order_stable`、行为照旧；
  `/docs`、`/openapi.json` 均 200 且含 14+ 条 trial/position/pair 路径。
- `docker-compose.yml` 已用 YAML 解析校验服务/端口/命名卷/环境变量；Dockerfile 关键指令核对无误。

---

## 七、目录结构

```
.
├── app/
│   ├── main.py        # FastAPI 入口 / 基础补答路由 / 挂载 trial 路由与别名 / OpenAPI 分组
│   ├── service.py     # 基础补答逻辑 + 领题入口中的试排版固定顺序/名单闸门
│   ├── trials.py      # 【新】配对、首位/末位试卷构造、固定顺序、统计与差值区间
│   ├── trial_api.py   # 【新】试排版老师/学生路由（含版本嵌套与统计别名入口）
│   ├── schemas.py     # 请求模型与 /docs 示例（含 pairs 多种写法兼容）
│   ├── db.py          # SQLite 连接、schema（含 position_trials/members）、时间工具
│   ├── seed.py        # MAKEUP_SEED_DEMO=1 示例班 + PT-DEMO-LIVE/DONE 两个演示试排版
│   └── config.py      # 环境变量配置
├── scripts/
│   ├── run_e2e.py                  # 基础补答 52 项端到端核验（含两次真实重启）
│   └── run_position_trial_e2e.py   # 【新】对照试排版 61 项核验（含两次真实重启）
├── tests/
│   └── support_app.py   # 仅 E2E 使用的自退出 ASGI 包装
├── Dockerfile
├── docker-compose.yml
├── requirements.txt   # 实测版本完整锁定
└── README.md
```

## 八、尚未完成 / 已知限制

- **本开发沙箱内依然没有 docker CLI / daemon，也没有 root/sudo 与可用 user namespace**
  （`unshare -Ur` 被拒），所以 `docker compose up --build` 没能在这台机器上真正跑起来。
  已完成的替代验证：Compose YAML 解析与字段校验、Dockerfile 指令核对、依赖装进本地 venv
  （FastAPI 0.165 / Pydantic 2.14），并用与容器相同的启动入口 `uvicorn app.main:app`
  真实起服务 curl 关键请求；全部业务逻辑由两个 E2E 脚本（共 113 项、含 4 次真实进程重启）覆盖。
  另：开发中发现新版 anyio 可能让 yield 依赖的建连与端点跨线程，已把每请求 SQLite 连接改为
  `check_same_thread=False`（连接不跨请求共享、不并发使用），消除了一个偶发 500。
  在装有 Docker 的机器上预期可直接 `docker compose up --build`，如守护进程使用旧命名卷，
  新增表会由 `CREATE TABLE IF NOT EXISTS` 自动补齐，但演示 trial 种子只在库为空时写入。
- 老师端接口没有鉴权（随堂测内网工具定位）；“知道 trial 编号即可查结果”，公网使用应加
  登录/Token 与 CORS 策略，并考虑学生端试卷接口的身份校验强度。
- “每人只进一对”按**本次提交的名单**校验；允许同一批学生在以后针对新题版的新 trial 中再次配对
  （跨轮次实验通常需要同一批人）。若要做跨 trial 的全局互斥，需要额外加约束/查询。
- 列表接口未加分页；SQLite 单文件适合一个班/年级规模（单 trial 上限 30 对=60 人，与需求一致）。
- 截止判定依赖服务器时钟；未做“宽限提交秒数”，当前语义为截止时刻（含）前可交。
- 随机分配默认不可复现（`SystemRandom`）；响应不回传随机种子，需要审计/复现时可在发题请求
  里显式传 `seed`，种子会落库并在详情中回显。
