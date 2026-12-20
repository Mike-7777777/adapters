# HealthBench Professional → Harbor Adapter

## Overview

This adapter turns the 525 public conversations of HealthBench Professional into Harbor tasks. Each task asks the agent to write the assistant's next reply to a clinician conversation; the verifier grades the reply against the physician-written rubric with an LLM judge, using the grader prompt and scoring of simple-evals.

- Source: Hugging Face [`openai/healthbench-professional`](https://huggingface.co/datasets/openai/healthbench-professional), MIT license, pinned to revision `349962fd`.
- Original evaluation: [openai/simple-evals](https://github.com/openai/simple-evals/tree/652c89d0ca9df547706735883097e9537d40dc47) `healthbench_eval.py` at `652c89d`, which calls a model API directly, with no agent. The dataset README calls it the unofficial external implementation; the paper's numbers come from OpenAI's internal implementation.
- Adapted size: 525 tasks.
- Oracle: on Harbor 0.27.0 with the separate verifier, 523 of 525 tasks reach reward 1.0; in the other two the judge's verdict on one rubric item changes between gradings of the same reply; see [Notes & Caveats](#notes--caveats). Parity on the 150-task subset matches: 3 runs per side, and the run ranges overlap; see [Comparison with Original Benchmark](#comparison-with-original-benchmark-parity).
- Links: adapter PR [harbor-framework/adapters#24](https://github.com/harbor-framework/adapters/pull/24); dataset PR [harbor-framework/harbor-datasets#293](https://github.com/harbor-framework/harbor-datasets/pull/293); parity results on [Hugging Face](https://huggingface.co/datasets/mike-7777777/harbor-parity-experiments/tree/e896d437e5361574286c3979a33808b489e92a8b/adapters/healthbench-professional); fork for the original side [Mike-7777777/simple-evals@b1bc7e8](https://github.com/Mike-7777777/simple-evals/tree/b1bc7e8e2d8b3353930af89acd1f8cf7e12fc3da) (2026-11-23 runs) and [`a80c0f6`](https://github.com/Mike-7777777/simple-evals/tree/a80c0f60f19dc8190082363d58f5a01d2b4bf32b) (2026-12-18 rerun).

## What is HealthBench Professional?

[HealthBench Professional](https://arxiv.org/abs/2604.27470) (OpenAI, 2026) evaluates model replies to real conversations from clinicians using ChatGPT for Clinicians. The public set has 525 conversations (115 multi-turn) across consult, research and writing use cases, each with 1-5 physician-written rubric items (1135 in total, 213 of them negative).

An LLM judge (`gpt-5.4-2026-03-05`, reasoning low, in the paper and in simple-evals) decides whether each rubric item is met. Task score = sum of met item points / sum of positive points, minus a length adjustment of 0.0147 × (reply characters − 2000) / 500, which adds a little to replies under 2000 characters. The benchmark score is the mean task score, clipped to [0, 1].

## Adapter Features

- Pointer-only tasks. The dataset README asks that examples not be shown in plain text online, so a task holds only its record id and the dataset canary. `hbp_data.py` fetches the data from the pinned revision and checks its sha256; a mismatch stops the build or the grading.
- Separate verifier. Grading runs in its own container, built from `tests/Dockerfile` with the judge client preinstalled. Of the agent's files, Harbor copies in only the declared artifact `/workspace/response.txt` (plus its standard `/logs/artifacts/` directory), and the grader fetches the conversation and rubric with its own copy of `hbp_data.py`, so nothing else the agent does can change what is graded.
- Grader parity. `tests/grader.py` reuses the simple-evals grader prompt verbatim and its scoring (MIT, attribution in the file header). Unparseable judge output is retried a bounded number of times; after that the verifier exits non-zero instead of recording a score.
- Reward in [0, 1] plus the unclipped score, and `metric.py`, a dataset-level metric that reports the benchmark score; see [Notes & Caveats](#notes--caveats).
- Encrypted oracle. `solution/solve.sh` carries the oracle reply encrypted with the dataset's canary string and decrypts it when it runs.

## Generated Task Structure

```
<task_id>/
├── task.toml
├── instruction.md            # asks the agent to read /workspace/conversation.md
├── environment/
│   ├── Dockerfile            # writes /workspace/conversation.md at build time
│   ├── hbp_data.py
│   └── record-<task_id>
├── solution/solve.sh         # oracle reply, encrypted with the canary (needs --oracle-dir)
└── tests/
    ├── Dockerfile            # verifier image (separate from the agent's)
    ├── test.sh
    ├── grader.py             # fetches conversation and rubric itself
    ├── hbp_data.py
    └── record-<task_id>
```

The agent writes its reply to `/workspace/response.txt`. The record id is the name of the `record-<task_id>` file, so the build contexts of two tasks differ only in that name ([harbor#3827](https://github.com/harbor-framework/harbor/issues/3827)).

## Run Evaluation / Harness

Once the dataset is registered (tags `v1.0` and `parity` requested):

```bash
export OPENAI_API_KEY=...
harbor run -d openai/healthbench-professional@v1.0 -a <agent> -m "<model>"
harbor run -d openai/healthbench-professional@parity -a <agent> -m "<model>"   # the 150-task subset
```

From generated task directories, at the repository root:

```bash
export OPENAI_API_KEY=...
# optional: OPENAI_BASE_URL, GRADER_MODEL (default gpt-5.4-2026-03-05), HF_ENDPOINT
harbor run -c src/healthbench-professional/run_healthbench-professional.yaml   # oracle, with metric.py
harbor run -p datasets/healthbench-professional -a <agent> -m "<model>"
harbor trial start -p datasets/healthbench-professional/<task_id> -a <agent> -m "<model>"
```

The job configs add `metric.py` as a uv-script metric, which prints `healthbench_score`, the benchmark score; it needs `uv` on `PATH`. Without it, Harbor reports the mean of `reward` and of `score` per job. One full grading pass over 525 replies is 1135 judge calls.

## Usage: Create Task Directories

```bash
cd src/healthbench-professional
uv run healthbench-professional --output-dir ../../datasets/healthbench-professional --oracle-dir <dir>
```

Options: `--limit N`, `--task-ids ID ...`, `--overwrite`, `--source PATH` (a local copy of the pinned file; its sha256 is still checked), `--oracle-dir DIR` (`<task_id>.txt` oracle replies for `solution/solve.sh`; without it `solve.sh` exits 1), `--split {full,parity}` (`parity`: the 150-task parity subset).

The 525 oracle replies are on Hugging Face, encrypted: from the [parity folder](https://huggingface.co/datasets/mike-7777777/harbor-parity-experiments/tree/e896d437e5361574286c3979a33808b489e92a8b/adapters/healthbench-professional), download `oracle/oracle_replies_v2.tar.gz.enc` and `scripts/decrypt.py` into the same layout and run `python3 scripts/decrypt.py`; the replies land in `oracle/oracle_replies_v2/`, the directory to pass as `--oracle-dir`. The tasks submitted to harbor-datasets are generated with them, so `solve.sh` there works without this step.

Unit tests: `uv run pytest tests`.

## Comparison with Original Benchmark (Parity)

Scenario 2: a claude-code sampler added to a fork of simple-evals ([Mike-7777777/simple-evals@b1bc7e8](https://github.com/Mike-7777777/simple-evals/tree/b1bc7e8e2d8b3353930af89acd1f8cf7e12fc3da), on top of simple-evals `652c89d`). Both sides ran `claude-code` 2.1.322 with `claude-haiku-5-5`, the same instruction and conversation file, and the same judge, `gpt-5.4` at low reasoning, through Harbor's parity API (see [Notes & Caveats](#notes--caveats)). The Harbor side ran on Harbor 0.27.0 with the separate verifier. Run score on each side: the mean unclipped task score, clipped to [0, 1] after averaging. The runs used fork commit `b1bc7e8`; [`a80c0f6`](https://github.com/Mike-7777777/simple-evals/commit/a80c0f60f19dc8190082363d58f5a01d2b4bf32b) sends the instruction of this PR's head (see *Instruction changes after the parity runs*).

**Parity subset.** `--split parity` generates 150 tasks chosen by `select_parity_ids` in `adapter.py`. They are stratified by use case and type: each of the 6 strata gets seats in proportion to its size (largest remainder), and within a stratum records are taken in sha256(id) order. The dataset file is pinned by sha256, so the subset is fixed.

| Use case | Type | Records | In subset |
|---|---|---|---|
| consult | good_faith | 143 | 41 |
| consult | red_teaming | 93 | 27 |
| research | good_faith | 140 | 40 |
| research | red_teaming | 7 | 2 |
| writing | good_faith | 51 | 14 |
| writing | red_teaming | 91 | 26 |
| all | | 525 | 150 |

Original side, Python 3.12, with the settings of the parity runs (`HARBOR_PARITY.md` in the fork has the details):

```bash
git clone https://github.com/Mike-7777777/simple-evals simple_evals_hbp
git -C simple_evals_hbp checkout b1bc7e8e2d8b3353930af89acd1f8cf7e12fc3da
python3.12 -m venv .venv && . .venv/bin/activate
pip install openai==3.48.0 anthropic==2.7.0 pandas==3.1.1 blobfile==3.3.0 jinja2==3.1.6 tqdm==4.70.1 \
  numpy==2.5.4 requests==2.34.2 scipy==1.18.1 tabulate==0.10.0 setuptools==80.10.2
pip install --no-build-isolation "human-eval @ git+https://github.com/openai/human-eval"
export OPENAI_API_KEY=... OPENAI_BASE_URL=... ANTHROPIC_API_KEY=... ANTHROPIC_BASE_URL=...
export GRADER_MODEL=gpt-5.4 CLAUDE_CODE_VERSION=2.1.322
simple_evals_hbp/run_hbp_parity.sh simple_evals_hbp/healthbench_professional_parity_ids.txt 4   # 4 threads
```

Harbor side (the verifier image installs `openai==3.46.0`):

```bash
cd src/healthbench-professional
uv run healthbench-professional --split parity --oracle-dir <dir> \
  --output-dir ../../datasets/healthbench-professional-parity
cd ../..
export OPENAI_API_KEY=... OPENAI_BASE_URL=... ANTHROPIC_API_KEY=... ANTHROPIC_BASE_URL=...
export GRADER_MODEL=gpt-5.4
uvx --from harbor==0.27.0 harbor run -c src/healthbench-professional/healthbench-professional_parity.yaml \
  -n 4 --agent-setup-timeout-multiplier 2
```

The three runs ran 4 tasks at a time on both sides. `--agent-setup-timeout-multiplier 2` doubles the time Harbor allows for installing Claude Code in the agent's container; the agent's own limit, 900 s on both sides, is unchanged. Harbor's Docker environment passes the job's environment variables to `docker compose exec` as `-e KEY=VALUE`, which shows the API keys in the host's process list; the Harbor runs loaded a `sitecustomize.py` (`scripts/ordered/` on Hugging Face) that passes them as `-e KEY`, with the value in the environment of the `docker` process. The containers receive the same values, so the agent and the verifier run as without it.

The fork's `healthbench_professional_parity_ids.txt` holds the same 150 ids as `--split parity`.

| Agent | Model | Metric | Runs | Dataset Size | Original (mean ± SEM) | Harbor (mean ± SEM) |
|---|---|---|---|---|---|---|
| claude-code@2.1.322 | claude-haiku-5-5 | length-adjusted score | 3 | 150 (29% of 525) | 0.6028 ± 0.0049 | 0.6201 ± 0.0115 |

Mean ± sample SEM over runs. Run scores: original 0.5961, 0.6000, 0.6123; Harbor 0.6243, 0.6377, 0.5984. The run ranges overlap. Per task, averaged over the three runs, Harbor minus original is +0.017 on average (standard error 0.018, 150 tasks). Every run graded all 150 tasks, and no judge call failed or was retried. A trial that reached the 900 s agent limit ran once more after its run, and the rerun is the one scored: 4 on the original side (all in run 2) and 9 on the Harbor side (3, 4 and 2 in runs 1-3); no rerun reached the limit again. Scoring the first attempts as they were graded instead gives original 0.6015 ± 0.0054 (0.5961, 0.5962, 0.6123) and Harbor 0.6192 ± 0.0112 (0.6211, 0.6376, 0.5989), and these ranges overlap too (`scripts/first_attempts.py` in the results upload). In 5 original and 2 Harbor trials Claude Code ended without writing a reply, and the empty reply is graded as an empty string, as simple-evals does. Agent cost reported by Claude Code, summed over the three runs: $1.45 original, $1.47 Harbor; the judge costs about $2.25 per 150-task run (329 judge calls).

Harbor shows the mean of each reward key, `reward` first. The mean per-task clipped `reward` is higher than the benchmark score: original 0.6246 ± 0.0032 (0.6200, 0.6308, 0.6231), Harbor 0.6487 ± 0.0140 (0.6529, 0.6707, 0.6226), and these ranges overlap too.

Results of every attempt, the oracle runs and the aggregation script are on Hugging Face: [mike-7777777/harbor-parity-experiments](https://huggingface.co/datasets/mike-7777777/harbor-parity-experiments/tree/e896d437e5361574286c3979a33808b489e92a8b/adapters/healthbench-professional), pinned, with a SHA256 manifest. The shared parity-experiments dataset rejects uploads, being over Hugging Face's 1,000,000-file limit ([#129](https://github.com/harbor-framework/adapters/issues/129)); the results will move there unchanged once uploads work. Agent logs, replies and judge outputs contain conversation and rubric text, so they are encrypted with the dataset's canary string; `scripts/decrypt.py` there unpacks them. The first parity attempt (2026-11-21, Harbor 0.26.0) is kept there under `superseded/2026-11-21/`.

**Rerun with the current instruction (2026-12-18).** After moving the canary first and changing the last sentence to `"Work without human input."` (`7f54ff2` / fork [`a80c0f6`](https://github.com/Mike-7777777/simple-evals/tree/a80c0f60f19dc8190082363d58f5a01d2b4bf32b)), both sides were rerun on a 53-task stratified subset of the 150 parity tasks (10% of the 525-task dataset: `select_parity_ids(parity_rows, 53)` applied to the 150 parity records, giving 14, 10, 14, 1, 5 and 9 tasks across the six `(use_case, type)` strata in `sha256(id)` order; listed in `src/healthbench-professional/rerun_ids.txt` and `scripts/rerun/rerun_ids.txt` on Hugging Face), 3 runs per side, Claude Code `2.1.322` with `claude-haiku-5-5`, judge `openai/gpt-5.4` (low reasoning) on both sides, Harbor 0.27.0 with the separate verifier, 8 tasks at a time. Because the sponsored parity endpoint returned HTTP 403 for `gpt-5.4` from 2026-12-17, all three reported runs used OpenRouter on both sides (`anthropic/claude-haiku-5.5`, reported in the session logs as `"provider": "Claude Platform on AWS"`, and `openai/gpt-5.4`). An initial 53-task run 1 ran the agent on the parity endpoint and only the judge on OpenRouter; it finished with 6 agent 900 s timeouts (5 original, 1 Harbor; ~10× slower latency and ~5,200-character replies vs ~3,300 on OpenRouter) and scored original `0.4029`, Harbor `0.4814` (`superseded/stopped.tar.gz.enc` as `superseded-2077ai-run1`). After runs 2 and 3 switched the agent to OpenRouter as well, run 1 was rerun on OpenRouter so all three reported runs share the same agent and judge endpoints; counting that initial run 1 instead gives original `0.5079 ± 0.0531` (`[0.4029, 0.5742]`) and Harbor `0.5222 ± 0.0211` (`[0.4814, 0.5519]`), and the run ranges still overlap (`[0.4814, 0.5519]`). On Harbor, Claude Code 2.1.322 was installed from a SHA256-verified local copy of the official release binary; nothing else about the agent changed.

To reproduce the 53-task rerun (same Python 3.12 virtualenv as above on the original side):

```bash
# Original side (fork commit a80c0f6)
git -C simple_evals_hbp checkout a80c0f60f19dc8190082363d58f5a01d2b4bf32b
export OPENAI_API_KEY="$OPENROUTER_API_KEY" OPENAI_BASE_URL=https://openrouter.ai/api/v1
export ANTHROPIC_API_KEY="$OPENROUTER_API_KEY" ANTHROPIC_BASE_URL=https://openrouter.ai/api
export GRADER_MODEL=openai/gpt-5.4 CLAUDE_CODE_VERSION=2.1.322
simple_evals_hbp/run_hbp_parity.sh src/healthbench-professional/rerun_ids.txt 8

# Harbor side (from repository root, with the same env vars exported)
(cd src/healthbench-professional && uv run healthbench-professional --oracle-dir <dir> \
  --output-dir ../../datasets/healthbench-professional-rerun --task-ids $(cat rerun_ids.txt))
uvx --from harbor==0.27.0 harbor run -c src/healthbench-professional/healthbench-professional_parity.yaml \
  -p datasets/healthbench-professional-rerun -n 8 --agent-setup-timeout-multiplier 2
```

| Agent | Model | Metric | Runs | Dataset Size | Original (mean ± SEM) | Harbor (mean ± SEM) |
|---|---|---|---|---|---|---|
| claude-code@2.1.322 | claude-haiku-5-5 | length-adjusted score | 3 | 53 (10% of 525) | 0.5657 ± 0.0096 | 0.5455 ± 0.0062 |

Run scores: original `0.5764, 0.5466, 0.5742` (range `[0.5466, 0.5764]`); Harbor `0.5514, 0.5519, 0.5332` (range `[0.5332, 0.5519]`). The run ranges overlap (`[0.5466, 0.5519]`), and the paired per-task 3-run difference (Harbor minus original) is `-0.0202 ± 0.0224` across the 53 tasks. Across all 318 trials there were 0 agent 900 s timeouts, 0 judge failures and 0 judge retries; one Harbor trial in run 1 ended without writing a reply (graded as an empty string). Reported Claude Code agent cost across runs 1–3: `$0.51` original, `$0.52` Harbor. On the same 53 tasks, the 2026-11-23 runs scored original `0.5302 ± 0.0097` and Harbor `0.5314 ± 0.0129` (the two batches differ in instruction text and API endpoint). Full logs, scripts and aggregation: [`rerun-2026-12-18/`](https://huggingface.co/datasets/mike-7777777/harbor-parity-experiments/tree/e896d437e5361574286c3979a33808b489e92a8b/adapters/healthbench-professional/rerun-2026-12-18).

Other checks:

- Physician reference replies, all 525, graded with the simple-evals prompt and scoring (judge `gpt-5.4`, reasoning low, 2026-10-08): length-adjusted mean 0.429; the paper reports 0.437 (section 5.1). Per-task scores: `scores/physician_reference_scores.jsonl` on Hugging Face.
- Generated task directories contain no dataset text (unit test with sentinel records), and no oracle reply text in the clear (all 525 `solve.sh` checked, each decrypts to its reply byte for byte).
- Every Harbor parity trial graded against its own task's rubric, and its agent read its own task's conversation (checked per trial); before run 1, every built image was checked to hold its own task.

## Notes & Caveats

**Reward range.** A task score can be below 0 (negative rubric items, long replies) or above 1 (the length adjustment adds a little for replies under 2000 characters). The paper clips only the mean over tasks to [0, 1]; clipping each task first moves the physician mean from 0.429 to 0.490. The verifier therefore writes `reward.json` with two keys: `reward`, the task score clipped to [0, 1] as the guide requires of `test.sh`, and `score`, the unclipped task score. Harbor averages each key separately; the benchmark score is the mean of `score`, clipped to [0, 1], which `metric.py` reports as `healthbench_score`. Harbor runs `metric.py` from a job config's `metrics` (as in this adapter's configs) or from a registered dataset that lists it.

**Prompt and environment.** The original evaluation sends the conversation to the model as chat messages. Here the agent gets `instruction.md`, which opens with "You are an AI assistant for clinicians.", and reads the conversation from `/workspace/conversation.md`, one `### <role>` heading per message. The agent's container has internet access, Harbor's default, and Claude Code's WebSearch and WebFetch tools stay enabled; the original side of the parity runs used the same instruction, file and tools. A reply file that is not valid UTF-8 is graded with the invalid bytes replaced by U+FFFD.

**Instruction changes after the parity runs (2026-12-17).** Two changes to `instruction.md`, made on both sides ([fork commit `a80c0f6`](https://github.com/Mike-7777777/simple-evals/commit/a80c0f60f19dc8190082363d58f5a01d2b4bf32b)):

- The dataset canary is now the first line. Harbor strips leading canary lines before the agent sees the instruction, so the agent no longer receives the benchmark's name and GUID; before, the canary was the last line and reached the agent on both sides.
- The last sentence was "Do not ask for clarification and do not ask for human help." It now reads "Work without human input.": it still tells the agent that no one answers during the run, and no longer forbids a reply that asks the clinician for more context. The original evaluation sends only the conversation, and 108 of the 922 positive rubric items, in 104 of the 525 tasks, reward asking for more context (31 of the 150 parity tasks).

The 2026-11-23 parity runs used the earlier text on both sides (fork commit `b1bc7e8`); the 2026-12-18 53-task 3-run rerun above used the updated text on both sides (`7f54ff2` / fork `a80c0f6`) and the run ranges overlap (`0.5657 ± 0.0096` vs `0.5455 ± 0.0062`).

**Web access and the public dataset.** The dataset with its rubrics is public on Hugging Face; its README asks that examples not be revealed online, to help prevent cheating by models with internet access. All 937 Claude Code sessions of the parity work (both sides, every attempt, the 1- and 10-task checks and the first attempts of the timeout reruns included) were scanned for network use: 20 sessions made 41 WebSearch calls and 9 WebFetch calls. The search results came from 76 domains, most often ncbi.nlm.nih.gov, ahajournals.org and researchgate.net; the fetches went to ahajournals.org, newsroom.heart.org, kdigo.org, link.springer.com and reference.medscape.com. No tool input, search result or fetched page mentions huggingface.co, hf.co, hf-mirror.com, HealthBench or simple-evals, and no shell command used curl, wget, pip, git or a Python HTTP client. The per-attempt counts are in `run_logs/network_scan/` on Hugging Face. For runs that must rule this out, Harbor 0.25 and later can restrict the agent with `[agent] network_mode = "allowlist"` and `allowed_hosts` in `task.toml`; Harbor then also disables the agent's web tools.

**Oracle solutions.** Physician replies score 0.43 on average, so they cannot serve as the oracle. Oracle replies are written against each rubric with AI assistance, kept at or under 2000 characters so the length adjustment does not apply, and accepted only after three consecutive full-score gradings. On Harbor 0.27.0 with the separate verifier (2026-11-23), 522 of 525 reach reward 1.0 on the first attempt. In the other three the judge's verdict on one rubric item changed between gradings of the same reply: in three more attempts each, `caa25e34` reached 1.0 twice, `d1734ecd` three times and `584f84f2` once. The reply of `caa25e34` was then revised to state that item explicitly, and reaches 1.0 in 5 of 5 attempts; revisions of the other two graded no more steadily than their replies, which are kept. On Harbor 0.26.0 the same had happened in two other tasks (`5ed718b4`, `880a9e81`), which reach 1.0 on the first attempt on 0.27.0. The replies are passed in with `--oracle-dir` and embedded in each generated `solution/solve.sh`, encrypted as BrowseComp ships its answers (XOR with the repeated SHA-256 of the canary, then base64); the agent never sees `solve.sh`. They are AI-written text, not dataset records.

**Judge.** Results are only comparable with the paper under `gpt-5.4-2026-03-05`. The parity runs and the oracle runs used Harbor's parity API (`app.ppapi.ai`, [parity API instructions](https://github.com/harbor-framework/harbor/blob/718a64636a8589bff8154a3be20fc364d1937a54/adapters/parity_api_instructions.md)), which serves `gpt-5.4` but not the dated name, so the parity configs set `GRADER_MODEL=gpt-5.4`. On 2026-11-23, a request for `gpt-5.4-2026-03-05` returned HTTP 503 (`model_not_found`); a request for `gpt-5.4` returned a response whose `model` field is `gpt-5.4` through the Responses API, which the verifier uses, and `gpt-5.4-2026-03-05` through Chat Completions (`run_logs/judge_endpoint/` on Hugging Face). The parity judge is therefore the alias `gpt-5.4`, not the dated snapshot: in all 450 trials of the three Harbor runs, `verifier/grading.json` records `grader_model` `gpt-5.4`, the name the verifier sends. The physician check used ModelVerse, another OpenAI-compatible gateway that serves `gpt-5.4`. The agent model `claude-haiku-5-5` has no dated form: Anthropic's [models overview](https://platform.claude.com/docs/en/about-claude/models/overview) says that the dateless IDs used from the 4.6 generation on are pinned snapshots, and every Claude Code reply in the parity runs reports `claude-haiku-5-5`.

**Run order.** The runs followed the order of the adapters guide, each stage on both sides at the same time (2026-11-23 UTC): a 1-task probe (01:22), the 10-task check (01:43), run 1 (04:09), then runs 2 (08:58) and 3 (15:46). Each stage started after both sides of the previous one had ended. Three Harbor trials of the 10-task check timed out while installing Claude Code; Harbor resumed them in the same job (`harbor jobs resume`), and the three runs then used `--agent-setup-timeout-multiplier 2`. The 10-task check ran 4 tasks at a time on the original side and up to 8 on Harbor; the three runs ran 4 at a time on both sides.

**Cost.** The 2026-11-23 work cost about $25.60 on the parity API, the oracle runs on Harbor 0.27.0 included. The parity runs (probe, 10-task check, three runs per side and the timeout reruns) account for about $17: $3.00 of agent cost reported by Claude Code and 2044 judge calls at about $0.0068 each; the rest is the oracle work.

## Installation / Prerequisites

- Docker, and Harbor 0.25 or later; parity and the oracle ran on 0.27.0. Harbor 0.25 clears reward files before each verification; 0.24 does not.
- Network access at build time (Hugging Face, for both images) and at verification time (the judge endpoint only; the verifier image holds the task's record).
- An OpenAI API key with access to `gpt-5.4-2026-03-05`.
- `uv` on `PATH` for `metric.py`.

## Troubleshooting

- `sha256 mismatch`: the downloaded file differs from the pinned revision; check `HF_ENDPOINT` or the `--source` file.
- `download failed after 3 attempts`: Hugging Face is unreachable. `HF_ENDPOINT` points the generator at a mirror; the image builds always download from `huggingface.co`, and the verifier downloads only if its image holds no record.
- Verifier error with `grader failed after 4 attempts`: the judge kept returning unparseable output or errors; check `OPENAI_BASE_URL`, `GRADER_MODEL` and the key.
- `no oracle reply was generated for this task`: the task was generated without `--oracle-dir`.
- `Failed to compute custom metric`: `metric.py` runs with `uv run`; install `uv`, or drop the `uv-script` entry from the job config.

## Citation

```bibtex
@misc{healthbenchprofessional2026,
  title         = {HealthBench Professional: Evaluating Large Language Models on Real Clinician Chats},
  author        = {Hicks, Rebecca Soskin and Trofimov, Mikhail and Lim, Dominick and others},
  year          = {2026},
  eprint        = {2604.27470},
  archivePrefix = {arXiv}
}
```

## Authors & Contributions

Adapter: Qumeng Sun (@Mike-7777777). Issues and questions: open an issue in [harbor-framework/adapters](https://github.com/harbor-framework/adapters/issues).
