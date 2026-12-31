# ai-context-folder

A hands-on Python project for learning why one well-organized folder of context can be enough for many AI writing tasks. Instead of building a team of agents, give one model a short root instruction file and a set of plain-text files. Protect the trusted core, check each draft, and keep the files independent of any model provider.

Based on the Gumirov Brothers video [Anthropic Engineer: Stop Building AI Agents. 1 Folder Replaced a Team](https://youtu.be/YN0MNael3kg).

**Everything in `context/` is fictional demo content** about Brightleaf Tea Co, a small online loose-leaf tea shop. Its products, prices, and campaign results are invented for this exercise.

## The idea

- Start with a single model that reads the files it needs. Extra tools, long rule lists, and reviewer agents add cost without necessarily improving results.
- Keep the root file short: who you serve, what you want, and where each type of information lives.
- Show good examples and use checks you can verify. Vague wishes leave the model guessing.
- Separate a locked core from an active work zone. Uncontrolled rewrites create overlapping and contradictory files.
- Fill the core with knowledge supported by real results. A tidy folder alone will still produce ordinary writing.
- Keep everything as plain text so you can move between Claude, ChatGPT, and Gemini.

## Folder layout

```text
context/
  AGENTS.md              short root guide
  CLAUDE.md              imports AGENTS.md for Claude Code
  GEMINI.md              imports AGENTS.md for Gemini CLI
  PERMISSIONS.yaml       read-only, append-only, and editable files
  brand/voice.md         concrete do and don't examples
  product/facts.md       single source for product claims
  audience/newcomers.md  who the writing is for
  examples/              approved sample outputs
  lessons/lessons.md     dated, append-only lessons
  drafts/                active work zone
  proposals/             suggested changes awaiting human approval
ctxfolder/               Python package and ctxfolder CLI
scripts/                 offline evaluation and sample tasks
tests/                   offline pytest suite
```

The CLI is a teaching tool. It assembles a prompt with keyword matching, while an agent such as Claude Code can browse the same folder directly.

## Quick start

Requires Python 3.10 or newer. The default workflow is fully offline and needs no API key.

```bash
git clone https://github.com/DatumGirl/ai-context-folder.git
cd ai-context-folder
python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"

ctxfolder lint
ctxfolder build-prompt "Write a welcome email for a new customer"
ctxfolder draft "Write a social ad about our Starter Sampler" --save drafts/sampler.md
```

Run the CLI from the project root. Use `--context DIR` before or after a subcommand, or set `CTXFOLDER_CONTEXT`, to work on another folder. `python -m ctxfolder` works too.

```bash
make test       # run pytest
make eval       # run the offline evaluation
make check      # strict lint, tests, and evaluation
make demo       # show a prompt, a draft, and a blocked change
```

`make demo` uses a temporary copy of the context folder.

## Permissions

| Access | Files | Agent behavior |
| --- | --- | --- |
| `read-only` | Root guides, permissions, brand, product, audience, approved examples | Read only. Suggest changes in `proposals/`. |
| `append-only` | `lessons/lessons.md` | Add new entries at the end. Existing entries stay unchanged. |
| `editable` | `drafts/` and `proposals/`, except their README files | Create, change, and delete files. |

Unlisted files are read-only. If multiple rules match, the strictest permission wins. `PERMISSIONS.yaml` itself is always read-only for agents.

```bash
mkdir -p runs
cp context/product/facts.md runs/facts.md
echo "- A new, unapproved claim." >> runs/facts.md
ctxfolder guard --file product/facts.md --proposed runs/facts.md   # exits 1

echo "Try our Morning Mist green tea." > runs/draft.md
ctxfolder guard --file drafts/morning-mist.md --proposed runs/draft.md         # preview
ctxfolder guard --file drafts/morning-mist.md --proposed runs/draft.md --apply # save

# Review a complete proposed copy. Files missing from the copy count as deletions.
cp -R context runs/proposed-context
ctxfolder guard --proposed-dir runs/proposed-context

# Review edits an external agent already made to the working tree.
ctxfolder guard --git
ctxfolder guard --git --base HEAD
```

The guard prints a unified diff. A set of changes is applied only if all of them are allowed. Git review uses the permissions from the base revision, so changing `PERMISSIONS.yaml` in the working tree does not grant access.

Humans can still edit core files directly and review those edits in Git. The guard only controls changes that pass through `ctxfolder`; it does not change operating-system permissions. For a coding agent with direct file access, also restrict its tool permissions and require review before merging.

## Canary check

Van Halen put a requirement for M&Ms with no brown ones in its tour contracts. Brown M&Ms backstage signaled that a venue might have skipped other safety requirements. A small, arbitrary instruction in a prompt serves a similar purpose.

```bash
mkdir -p runs
ctxfolder build-prompt "Write a welcome email" --output runs/prompt.md
ctxfolder canary insert runs/prompt.md --output runs/prompt-canary.md --state runs/canary.json
# Give runs/prompt-canary.md to any model and save its answer as runs/answer.md.
ctxfolder canary check runs/answer.md --state runs/canary.json
```

The model must end its response with the unique marker. If the marker is missing, review the whole draft. Passing only shows that this one instruction was followed; it does not prove the content is correct. Add `--strip` to a passing check to print the answer without the marker.

`ctxfolder draft` adds and checks a canary automatically and removes it before saving. Use `--no-canary` to skip it. See a failure with:

```bash
ctxfolder draft "Write a welcome email" --mock-fail-canary
```

## Record lessons

```bash
ctxfolder lesson add "Open welcome emails with one specific activity." \
  --evidence "Fictional demo: readers clicked the activity-focused email more often." \
  --source "demo experiment"
```

Each entry gets today's date in America/Chicago; override it with `--date YYYY-MM-DD`. An entry without `--evidence` is marked `unverified`. Prompt building includes the five most recent supported entries by default. A human reviews lessons periodically and promotes durable ones into the locked core.

## Switch models

Every provider receives the same assembled prompt. The default provider is `mock`, even if API keys are present in your environment.

```bash
ctxfolder draft "Write a social ad" --provider mock

export OPENAI_API_KEY=...
export OPENAI_MODEL=<model-name>
ctxfolder draft "Write a social ad" --provider openai

export ANTHROPIC_API_KEY=...
export ANTHROPIC_MODEL=<model-name>
ctxfolder draft "Write a social ad" --provider anthropic

export GEMINI_API_KEY=...
export GEMINI_MODEL=<model-name>
ctxfolder draft "Write a social ad" --provider gemini
```

Set your own keys and choose model names available to your account. Never commit keys. You can also select a provider with `CTXFOLDER_PROVIDER` and override a model with `--model`. Live requests may incur charges from your provider.

To work without the CLI, open `context/` in a coding assistant, or upload its Markdown files to ChatGPT, Claude, or Gemini and tell it to follow `AGENTS.md`. Start a coding assistant inside `context/` so it finds the root guide.

### Add a provider

Register a factory whose objects have `name`, `model`, and `generate(prompt)`:

```python
from ctxfolder.providers import register_provider

class MyProvider:
    name = "mine"
    model = "local"

    def generate(self, prompt: str) -> str:
        return "Your generated text"

register_provider("mine", lambda model, env: MyProvider())
```

A separately installed package can expose the same factory through the `ctxfolder.providers` entry-point group, making it available to the CLI.

## Lint and evaluation

`ctxfolder lint` reports missing required files, an oversized root file, broken links and heading anchors, vague instructions, duplicate or conflicting facts, and invalid permissions. Errors exit with status 1. Warnings do not fail unless you use `--strict`. Drafts and proposals are still checked for broken links, but their wording is excluded from style and duplicate checks.

The default root budget is 220 words and 30 lines, configured in `context/PERMISSIONS.yaml`. Duplicate detection and token counts are heuristics.

```bash
python scripts/eval.py
python scripts/eval.py --json --output runs/eval.json
```

The evaluation runs five tasks through the offline mock and also runs negative controls that deliberately omit the canary. It verifies the workflow. Mock results say nothing about how well a real model writes or follows instructions.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Lint failure, blocked change, failed canary, or failed evaluation |
| 2 | Invalid usage or another error |

## Milestones

| Milestone | What to do | Done when |
| --- | --- | --- |
| M1: Build a clean folder | Read `context/`. Adapt it to one recurring task of your own, keeping `AGENTS.md` to one screen. | `ctxfolder lint --strict` passes. |
| M2: Draft from selected context | Build a prompt, inspect which files were selected, and generate a mock draft. | You can explain the selected files and token estimate, and save a draft to `drafts/`. |
| M3: Lock the core | Try to change a product fact through the guard, then try an allowed draft edit. | The core change is blocked, the draft change is allowed, and core edits go through human review. |
| M4: Check and learn | Run passing and failing canaries. Add a lesson with evidence and one without. | You can distinguish a failed check, and only supported lessons appear in the next prompt. |
| M5: Evaluate and switch models | Run the evaluation. Optionally run the same task with two real providers. | The offline evaluation passes, and you have compared outputs or explained how to switch providers without editing the context. |

To make your own copy, replace the demo files by hand, update the links in `AGENTS.md`, adjust `PERMISSIONS.yaml`, and update `scripts/tasks.json` to match your files.
