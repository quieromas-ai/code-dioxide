// meta must be a pure literal: the Workflow tool rejects any expression in it (even "a" + "b").
export const meta = {
  name: "feature-lifecycle",
  description:
    "Plan, set up a worktree, implement, review, QA, deploy and merge one feature, pausing for a human at gates and when a stage asks.",
  phases: [
    { title: "Plan" },
    { title: "Setup" },
    { title: "Implement" },
    { title: "Review" },
    { title: "QA" },
    { title: "Deploy" },
    { title: "Merge" },
  ],
};

// Determinism rule: every agent() call is cached under a key chained over call order, prompt and
// options. A resumed run replays finished stages only if every earlier call is byte-identical, so
// nothing here may depend on a clock, randomness or the environment, and a human answer may only
// change calls made after the point where it is consumed. Answers are referenced by path; their
// text is read by the stage, never inlined.

// ---------------------------------------------------------------- schemas

const STRINGS = { type: "array", items: { type: "string" } };
// A full commit id (SHA-1 or SHA-256), as `git rev-parse HEAD` prints it.
const FULL_SHA = { type: "string", pattern: "^[0-9a-f]{40,64}$" };
const QUESTION = {
  type: "object",
  properties: { question: { type: "string" } },
  required: ["question"],
};

const PLAN_SCHEMA = {
  type: "object",
  properties: {
    steps: STRINGS,
    acceptance: STRINGS,
    needs_deploy: { type: "boolean" },
    needs_human: QUESTION,
  },
  required: ["steps", "acceptance", "needs_deploy"],
};

const SETUP_SCHEMA = {
  type: "object",
  properties: {
    head_sha: { type: "string" },
    reused: { type: "boolean" },
    exit_code: { type: "integer" },
    error: { type: "string" },
  },
  required: ["head_sha", "exit_code"],
};

const IMPLEMENT_SCHEMA = {
  type: "object",
  properties: {
    commits: STRINGS,
    tests_green: { type: "boolean" },
    head_sha: FULL_SHA,
    needs_human: QUESTION,
  },
  required: ["commits", "tests_green", "head_sha"],
};

// One entry per path of `git diff --name-only base...branch`: reviewed (its diff or the file was
// read) or skipped with a reason (e.g. a generated file).
const COVERAGE = {
  type: "array",
  items: {
    type: "object",
    properties: {
      path: { type: "string" },
      status: { enum: ["reviewed", "skipped"] },
      reason: { type: "string" },
    },
    required: ["path", "status"],
  },
};

// Every test or linter result a review or QA stage states: the command as run, its result, and
// where the result came from. The server compares executed/cached entries with the stage's own
// Bash commands (`claims_unverified`); a warning only, this script never reads it.
const CHECKS = {
  type: "array",
  items: {
    type: "object",
    properties: {
      command: { type: "string" },
      // not_run: the check never executed (no device, a missing tool): neither pass nor fail.
      result: { enum: ["pass", "fail", "not_run"] },
      source: { enum: ["executed", "cached", "reused", "not_verified"] },
      evidence_path: { type: "string" },
      tests_executed: { type: "integer", minimum: 0 },
    },
    required: ["command", "result", "source"],
  },
};

const REVIEW_SCHEMA = {
  type: "object",
  properties: {
    verdict: { enum: ["approve", "changes"] },
    findings: STRINGS,
    coverage: COVERAGE,
    checks: CHECKS,
    needs_human: QUESTION,
  },
  required: ["verdict", "findings", "coverage", "checks"],
};

// How QA obtained its test verification of the head; separate from `checks` (every claim).
const VERIFICATION = {
  type: "object",
  properties: {
    mode: { enum: ["executed", "cached", "reused", "none"] },
    command: { type: "string" },
    log_path: { type: "string" },
  },
  required: ["mode", "command", "log_path"],
};

const QA_SCHEMA = {
  type: "object",
  properties: {
    gate: { enum: ["green", "red"] },
    failures: STRINGS,
    evidence: { type: "string" },
    head_sha: FULL_SHA,
    checks: CHECKS,
    verification: VERIFICATION,
    needs_human: QUESTION,
  },
  required: ["gate", "failures", "evidence", "head_sha", "checks", "verification"],
};

// verify.sh's result (workflows/stage/verify.sh). command_exit_code != 0 is a red check, not a
// stage failure; exit_code (the script's own status) != 0 is a stage failure.
const VERIFY_SCHEMA = {
  type: "object",
  properties: {
    head_sha: { type: "string" },
    tree_clean: { type: "boolean" },
    command: { type: "string" },
    command_exit_code: { type: "integer" },
    log_path: { type: "string" },
    duration_s: { type: "number" },
    mode: { enum: ["executed", "reused"] },
    exit_code: { type: "integer" },
    error: { type: "string" },
  },
  required: ["head_sha", "command_exit_code", "log_path", "mode", "exit_code"],
};

const DEPLOY_SCHEMA = {
  type: "object",
  properties: { deployed: { type: "boolean" }, health_checks: STRINGS, needs_human: QUESTION },
  required: ["deployed", "health_checks"],
};

const MERGE_SCHEMA = {
  type: "object",
  properties: {
    merge_sha: { type: "string" },
    pr_url: { type: "string" },
    already_merged: { type: "boolean" },
    needs_human: { type: "boolean" },
    reason: { type: "string" },
    exit_code: { type: "integer" },
    error: { type: "string" },
  },
  required: ["already_merged", "exit_code"],
};

// "unclear" lets the model decline to classify; the gate then asks the human again.
const INTERPRET_SCHEMA = {
  type: "object",
  properties: {
    action: { enum: ["continue", "amend", "abort", "unclear"] },
    extra_rounds: { type: "integer", minimum: 0 },
    guidance: { type: "string" },
  },
  required: ["action", "extra_rounds", "guidance"],
};

// ---------------------------------------------------------------- run state

const A = args;
const ROLES = A.roles;
const INPUTS = `${A.run_dir}/inputs`;
const BRIEF = `${INPUTS}/brief.md`;
const PINNED_PLAN = `${INPUTS}/plan.json`;
const STAGE_SCRIPTS = `${A.run_dir}/script/stage`;
// The caller's message (input_context.merge_subject, a read-only input) when given, used verbatim;
// otherwise the merge stage writes one under out/, the run's only writable dir.
const GIVEN_SUBJECT = A.merge_subject_file || null;
const SUBJECT_FILE = GIVEN_SUBJECT || `${A.run_dir}/out/merge-subject.txt`;
const EVIDENCE = `${A.run_dir}/out/evidence`;
// Only for a project declared in the dioxide home's projects.yaml: the read-only file holding its
// verify command. Absent (undeclared, or args frozen before it existed): no verify stage at all.
const VERIFY_COMMAND = A.verify_command || null;
const ANSWERS = A.answers || [];

let lastQaLabel = null; // the label of the QA stage that ran last (merge_strategy none's stage)
let head = null; // the head the implementer last committed: what a review round reads
const testCounts = []; // {head, stage, command, count} of every count a review or QA stage stated
let epoch = 0; // k of the last consumed answer; labels after it carry "@a{k}"
let nextAnswer = 0; // index into ANSWERS; answers are consumed strictly in order
const guidance = []; // human guidance from interpret stages, in the order it was given
const outcome = { branch: A.branch, gate: null, review: null };

class Halt {
  constructor(value) {
    this.value = value;
  }
}

function halt(status, stage, extra = {}) {
  throw new Halt({ status, stage, ...extra, result: { ...outcome } });
}

function label(base) {
  return epoch === 0 ? base : `${base}@a${epoch}`;
}

function sh(value) {
  return "'" + String(value).replace(/'/g, "'\\''") + "'";
}

function answerPath(k) {
  return `${INPUTS}/answers/${k}.md`;
}

// A check's command without what differs between two stages running the same thing: whitespace, a
// `cd <worktree> &&`, PYTHON* settings, a venv's or the system's bin directory, `python -m`.
const PYTHON_SETTINGS = /^(?:PYTHON[A-Z]*=(?:"[^"]*"|'[^']*'|[^\s"']*) )+/;
const BIN_DIR = /^(?:(?:\/\S*\/)?\.?venv|(?:\/usr|\/usr\/local|\/opt\/homebrew)?)\/bin\//;

function commandKey(command) {
  let text = command.trim().replace(/\s+/g, " ");
  for (const dir of [A.worktree, sh(A.worktree), `"${A.worktree}"`]) {
    if (text.startsWith(`cd ${dir} && `)) text = text.slice(`cd ${dir} && `.length);
  }
  text = text.replace(PYTHON_SETTINGS, "").replace(BIN_DIR, "");
  return text.replace(/^python[\d.]* -m /, "");
}

function noteTestCounts(stageLabel, headSha, checks) {
  for (const check of checks || []) {
    if (!Number.isInteger(check.tests_executed) || typeof check.command !== "string") continue;
    if (check.source === "not_verified" || check.result === "not_run") continue;
    const entry = { head: headSha, stage: stageLabel, command: commandKey(check.command) };
    testCounts.push({ ...entry, count: check.tests_executed });
  }
}

// Reviewers and QA that ran one command on the approved head must state one test count. A
// difference is reported with the result (a flaky or misread run), it never fails the gate.
function flagTestCounts(approvedHead) {
  const commands = new Map();
  for (const { head: at, stage: by, command: key, count } of testCounts) {
    if (at !== approvedHead) continue;
    commands.set(key, { ...commands.get(key), [by]: count });
  }
  const differing = [...commands]
    .filter(([, counts]) => new Set(Object.values(counts)).size > 1)
    .map(([key, counts]) => ({ command: key, counts }));
  if (differing.length > 0) outcome.test_count_mismatches = differing;
  else delete outcome.test_count_mismatches;
}

// The next unconsumed answer if it belongs to this ask point, else null.
function takeAnswer(askLabel, mode) {
  const answer = ANSWERS[nextAnswer];
  if (!answer || answer.label !== askLabel || answer.mode !== mode) return null;
  nextAnswer += 1;
  epoch = answer.k;
  return answer;
}

// An unconsumed answer left over at an ask or at the end means the answers do not fit this
// run's history.
function requireAnswersConsumed(stage, where) {
  const pending = ANSWERS[nextAnswer];
  if (pending) {
    halt("stage_failed", stage, {
      error: `answer ${pending.k} (${pending.label}, ${pending.mode}) was not consumed by ${where}`,
    });
  }
}

function ask(stage, kind, question) {
  requireAnswersConsumed(stage, "this ask");
  halt("needs_human", stage, { kind, question });
}

// JSON with recursively sorted keys: a cached result whose keys come back in another order must
// not change a later prompt.
function canonical(value) {
  const sorted = (v) => {
    if (Array.isArray(v)) return v.map(sorted);
    if (v === null || typeof v !== "object") return v;
    return Object.fromEntries(
      Object.keys(v)
        .sort()
        .map((key) => [key, sorted(v[key])]),
    );
  };
  return JSON.stringify(sorted(value), null, 2);
}

function questionOf(result) {
  const asked = result.needs_human;
  if (!asked) return null;
  if (typeof asked === "object" && asked.question) return asked.question;
  return "This stage needs a human decision.";
}

// ---------------------------------------------------------------- prompts

function preamble() {
  return [
    `You are one stage of an automated feature workflow (task ${A.task_id}). Stage contract:`,
    "- No human is available while you work. Do not ask questions in prose; if a decision " +
      "only a human can make blocks you and your output schema has a needs_human field, set " +
      "it with one clear question and stop.",
    `- Work only in the task worktree ${A.worktree}. You have no working-directory option: ` +
      `use absolute paths and \`git -C ${A.worktree}\`. Change nothing outside it unless this ` +
      "stage says so.",
    "- This stage may be a re-run after an interruption: first check what is already done " +
      "and never repeat a completed side effect.",
    "- Do not delegate to other agents or orchestration tools.",
    `- Task inputs are read-only files under ${INPUTS}/; read them from disk when referenced.`,
    "- Finish by returning only the structured output this stage asks for.",
  ].join("\n");
}

// Only for agent stages that do judgement work; script stages (setup, verify, merge) never get it.
function guidanceSection() {
  if (guidance.length === 0) return "";
  return "Human guidance so far (oldest first):\n" + guidance.map((g) => `- ${g}`).join("\n");
}

function planSection(plan) {
  if (plan) return "Approved plan:\n" + canonical(plan);
  return `Approved plan: read ${PINNED_PLAN}.`;
}

function answersSection(ks) {
  if (ks.length === 0) return "";
  const files = ks.map((k) => `- ${answerPath(k)}`).join("\n");
  return (
    "You asked a human a question in an earlier run of this stage. Read the answer(s) and act " +
    "on them:\n" +
    files
  );
}

function prompt(...sections) {
  return [preamble(), ...sections].filter((s) => s).join("\n\n");
}

// The first plan is a full research pass. An amend (a call with the previous plan) is a revision:
// the planner keeps what the guidance does not touch and re-inspects only what it does, so the
// amend does not repeat the first pass's discovery.
const PLAN_CONTENT =
  "ordered steps, acceptance criteria, and whether the change needs a deploy before merge. The " +
  "plan covers the implementation work only: creating the worktree and merging are done by the " +
  "workflow itself after review and QA, and are not plan steps.";

function planOpening(previous) {
  if (!previous) {
    return (
      `Stage: plan. Read the task brief at ${BRIEF} and inspect the repository at ${A.repo} ` +
      `(base branch ${A.base_branch}). Write an implementation plan: ${PLAN_CONTENT}`
    );
  }
  return (
    `Stage: plan (amend). The task brief is at ${BRIEF}; the repository is at ${A.repo} ` +
    `(base branch ${A.base_branch}). Revise your previous plan below: apply the human guidance, ` +
    "keep the steps and acceptance criteria it does not affect as they are, and re-inspect only " +
    "the files that the guidance or the changed steps touch. Return the full revised plan: " +
    PLAN_CONTENT
  );
}

function planPrompt(previous) {
  return prompt(
    planOpening(previous),
    A.plan_pinned ? `A previously approved plan is in ${PINNED_PLAN}; revise it.` : "",
    previous ? "Your previous plan was:\n" + canonical(previous) : "",
    guidanceSection(),
  );
}

// Script stages are mechanical: the preamble, the exact command, and how to relay its result.
// No plan content and no human guidance reach them.
// Script stages also run without a role (SCRIPT_AGENT): the runtime's default agent, on
// A.script_model when the user set one (a cheap model is enough), else on the parent session's
// model. A user-defined persona (a planner, or any other role) may forbid writes or commands,
// and dioxide cannot rely on what a role definition says.
const SCRIPT_AGENT = null;
const SCRIPT_MODEL = A.script_model || null;
// A.plan_amend_model, when the user set one, is the plan stage's model on an amend (a plan call
// that has a previous plan, or any plan call of a run with a pinned plan); the first plan and,
// when it is unset, every plan round run on the planner role's model.
const PLAN_AMEND_MODEL = A.plan_amend_model || null;
const SCRIPT_RESULT =
  "Run it once. Return the JSON object it prints on stdout verbatim, adding exit_code (its " +
  "exit status as an integer). If it prints no JSON, return exit_code, its stderr as error, " +
  "and empty values for the other required fields. Do not retry or work around a failure. " +
  "This stage makes no decision of its own: running this command was decided by the workflow " +
  "and the approvals before it.";

function command(script, ...params) {
  return ["bash", `${STAGE_SCRIPTS}/${script}`, ...params].map((p, i) => (i ? sh(p) : p)).join(" ");
}

function setupPrompt() {
  return prompt(
    "Stage: setup. Run exactly this command and nothing else:\n" +
      command("setup.sh", A.repo, A.base_branch, A.branch, A.worktree) +
      "\n" +
      SCRIPT_RESULT,
  );
}

// Ruling: the declared command must finish in under 10 minutes; 600000 ms is the Bash tool's
// documented per-call maximum (its default is shorter and would move the command to the
// background).
function verifyPrompt(base) {
  return prompt(
    "Stage: verify. Run exactly this command and nothing else, in the foreground, with the " +
      "Bash tool timeout set to 600000 (milliseconds), and wait for it to finish:\n" +
      command("verify.sh", A.worktree, VERIFY_COMMAND, EVIDENCE, base) +
      "\n" +
      SCRIPT_RESULT,
  );
}

// The open item of a red verify: the command, its exit code and its log.
function verifyItems(verified) {
  return [
    `The project's verify command \`${verified.command}\` exited ` +
      `${verified.command_exit_code} at head ${verified.head_sha}; its log is ` +
      `${verified.log_path}. Make it pass.`,
  ];
}

// The green verify of this round as evidence for the review or QA stage. The result file is
// named from the label, the log from the (cached) result: a reused result names the log of the
// run that executed.
function verifySection(base, verified, reuse) {
  if (!verified) return "";
  const dirty =
    verified.tree_clean === true
      ? ""
      : " The worktree had uncommitted changes when it ran, so this log is not evidence for " +
        `head ${verified.head_sha}.`;
  return (
    "Verify evidence: the workflow ran the project's declared verify command " +
    `\`${verified.command}\` for head ${verified.head_sha}; it exited 0 (${verified.mode}). ` +
    `Result: ${EVIDENCE}/${base}/result.json. Log: ${verified.log_path}.` +
    dirty +
    " " +
    reuse
  );
}

const REVIEW_REUSE =
  "You may reuse it (source reused, evidence_path the log), accept a cached result or run it " +
  "again; say which in checks.";
const QA_REUSE =
  "You may reuse it or other evidence for the same head sha (the engineer's or a reviewer's), " +
  "accept a cached result or run it again; record which in verification.mode.";

// Where a stage that runs commands keeps their logs, so QA and the reviewers find them. The
// label is the epoch-free one, so a re-run's prompt stays unchanged.
function evidenceRule(stageLabel) {
  return (
    "Save the output of every command whose result others should see (test runs, builds, " +
    `device or UI flows) under ${EVIDENCE}/${stageLabel}/ (create it), never under /tmp or ` +
    "elsewhere outside the run, and name those files in your report."
  );
}

function implementPrompt(plan) {
  return prompt(
    "Stage: implement. Ground truth first: run " +
      `\`git -C ${sh(A.worktree)} log ${sh(`${A.base_branch}..${A.branch}`)}\` and inspect ` +
      "the worktree to see what is already done; continue from there.",
    `Implement the task in ${BRIEF} following the plan, committing on branch ${A.branch}. ` +
      "Report the commits on the branch, whether the tests pass and the head sha (the full " +
      `sha printed by \`git -C ${sh(A.worktree)} rev-parse HEAD\`). ` +
      evidenceRule("implement"),
    planSection(plan),
    guidanceSection(),
  );
}

function fixPrompt(kind, plan, items, stageLabel) {
  return prompt(
    `Stage: ${kind} fixes. Address every item below in the worktree, committing on branch ` +
      `${A.branch}. The task is in ${BRIEF}. Report the new commits, whether the tests pass and ` +
      `the head sha (the full sha printed by \`git -C ${sh(A.worktree)} rev-parse HEAD\`). ` +
      evidenceRule(stageLabel),
    "Items:\n" + items.map((item) => `- ${item}`).join("\n"),
    planSection(plan),
    guidanceSection(),
  );
}

// Shared by the review and QA prompts: how a test or linter claim is recorded.
const CLAIMS =
  "Every test or linter result you mention goes into checks (an empty list when you mention " +
  "none): copy the command exactly as you ran it, and give its result. Set source to " +
  "executed only for a command you ran in this session, cached when it ran here but the tool " +
  "reported up-to-date work, reused when you took the result from the verify log or from " +
  "another stage's evidence file (name that file in evidence_path), not_verified when you " +
  "repeat a claim you did not check. tests_executed, when the output states it, is the number " +
  "of tests the command ran. Fill tests_executed when the runner prints a count. A test run " +
  "that executed zero tests is not a pass (for example a runner that reports no tests ran). " +
  "Fix the invocation and re-run, or record the check as not_verified. Not re-running tests " +
  "is acceptable when you say so. A check you could not run at all (no device or simulator, a " +
  "missing tool) has result not_run and source not_verified, never fail; say why in evidence.";

function reviewPrompt(plan, verifyNote = "") {
  return prompt(
    `Stage: review. List the changed paths with \`git -C ${sh(A.worktree)} diff --name-only ` +
      `${sh(`${A.base_branch}...${A.branch}`)}\` and review the change \`git -C ` +
      `${sh(A.worktree)} diff ${sh(`${A.base_branch}...${A.branch}`)}\` against the task in ` +
      `${BRIEF} and the plan. Do not narrow that diff by pathspec: tests, fakes and other ` +
      "non-production paths are in scope. Every listed path gets a coverage entry. Files added " +
      "on the branch (git status A), including new test files, are reviewed as code. Seeing a " +
      "path in --stat output is not a review of it: open its diff or read the file. A generated " +
      "file may be skipped with a reason. Do not modify files or commits. " + CLAIMS + " Return " +
      "approve, or changes with concrete findings, the coverage and the checks.",
    verifyNote,
    planSection(plan),
    guidanceSection(),
  );
}

// Shared by every QA prompt: how the verification of the head was obtained.
const VERIFICATION_RULE =
  "In verification, record how the head's test verification was obtained: mode executed when " +
  "you ran it in this session, cached when you ran it but the tool reported up-to-date work, " +
  "reused when you took the result of the same head sha from a log or another stage's " +
  "evidence (log_path names that file), none when no test command was run or reused; command " +
  "is the command (empty for none) and log_path its log (empty when there is none).";

function qaPrompt(plan, stageLabel, verifyNote = "") {
  return prompt(
    `Stage: QA. Verify branch ${A.branch} in the worktree against the acceptance criteria of ` +
      `the task in ${BRIEF} and the plan. Do not modify files or commits, with one exception: ` +
      `create the directory ${A.run_dir}/out/evidence/${stageLabel}/ and save every evidence ` +
      "file (screenshots, logs) there; it is the only place you may write. Earlier stages keep " +
      `their logs under ${EVIDENCE}/<stage>/: read them before recording a check as not_run. ` +
      CLAIMS + " " +
      VERIFICATION_RULE + " " +
      "Return green or red with the failures, your evidence with the paths of those files, the " +
      "checks, the verification, and the head sha " +
      `you verified (the full sha printed by \`git -C ${sh(A.worktree)} rev-parse HEAD\`).`,
    verifyNote,
    planSection(plan),
    guidanceSection(),
  );
}

function deployPrompt(plan) {
  return prompt(
    `Stage: deploy. Deploy branch ${A.branch} from the worktree and run health checks. First ` +
      "check whether this exact head is already deployed and healthy; if so, do not redeploy.",
    plan ? "" : `If the plan in ${PINNED_PLAN} says no deploy is needed, deploy nothing.`,
    planSection(plan),
    guidanceSection(),
  );
}

// `blocked`: the reason of the previous merge attempt's needs_human (null on the first), so a
// rewritten subject does not repeat a refused one.
function mergePrompt(approvedHead, blocked) {
  const params = [
    A.repo,
    A.base_branch,
    A.branch,
    A.worktree,
    approvedHead,
    A.merge_strategy,
    A.task_id,
    SUBJECT_FILE,
  ];
  const cmd = command("merge.sh", ...params, ...(GIVEN_SUBJECT ? ["given"] : []));
  if (GIVEN_SUBJECT) {
    return prompt(
      "Stage: merge. The commit message is given (read-only); do not write one. Run exactly " +
        "this command:\n" +
        cmd +
        "\n" +
        SCRIPT_RESULT,
    );
  }
  const range = sh(`${A.base_branch}..${A.branch}`);
  return prompt(
    `Stage: merge. First write a one-line commit subject for this change to ${SUBJECT_FILE}. ` +
      `Describe only this task's change: the brief in ${BRIEF} (if it states the merge commit ` +
      "subject or what it must name, follow it exactly) and the branch's own commits " +
      `(\`git -C ${sh(A.worktree)} log ${range}\`). Follow the repository's commit conventions ` +
      `as \`git -C ${sh(A.repo)} log ${sh(A.base_branch)}\` shows them; never read the log of ` +
      "the repository's checked-out branch (it may be unrelated work) and never copy an " +
      "existing commit's subject. " +
      (blocked ? `The previous merge attempt was refused: ${blocked}\nRewrite the subject. ` : "") +
      "Then run exactly this command:\n" +
      cmd +
      "\n" +
      SCRIPT_RESULT,
  );
}

// Self-contained (question, answer path, every rule), so it runs without a role.
function interpretPrompt(askLabel, kind, question, k) {
  return prompt(
    `Stage: interpret a human answer. The workflow paused at ${askLabel} (${kind}) and asked:\n` +
      question,
    `Read the answer in ${answerPath(k)} and classify it: continue (go on as planned), amend ` +
      "(re-plan with the answer's changes), abort (stop the task) or unclear (the answer does " +
      "not clearly pick one of continue, amend or abort; never guess abort). extra_rounds is " +
      "the number of further review/QA rounds the answer grants (0 if none). guidance holds " +
      "only what the human added beyond the decision itself, in a few sentences; when the " +
      'answer adds nothing (for example a bare "approved"), guidance is an empty string. ' +
      "Never restate or summarise the plan, the question or earlier guidance in it. For amend, " +
      "guidance carries the changes the human asked for.",
  );
}

// ---------------------------------------------------------------- stages

// One agent stage. A stage that asked a human before is re-run with the answer path(s) appended
// to its unchanged prompt, under the new epoch's label; that is the only intended cache miss.
// Script stages (setup, verify, merge) pass `asks: false`: their result is checked by the caller.
// A null agentType leaves it out of the options: the runtime's default agent runs the stage.
// A null model leaves it out too (the agent's or the session's model).
async function stage(
  base,
  agentType,
  phaseTitle,
  schema,
  buildPrompt,
  { asks = true, model = null } = {},
) {
  const answered = asks ? takeReruns([base])[0] : [];
  const stageLabel = label(base);
  const text = [buildPrompt(), answersSection(answered)].filter((s) => s).join("\n\n");
  const options = { label: stageLabel, phase: phaseTitle, schema };
  if (agentType) options.agentType = agentType;
  if (model) options.model = model;
  const result = await agent(text, options);
  if (result === null) halt("stage_failed", stageLabel);
  const question = asks ? questionOf(result) : null;
  if (question !== null) ask(stageLabel, "question", question);
  return result;
}

// Consumes the rerun answers addressed to any of `bases` (in answer order; each consumption
// moves the epoch, so the labels are recomputed every time). Returns the answer ks per base.
function takeReruns(bases) {
  const answered = bases.map(() => []);
  for (let found = true; found; ) {
    found = false;
    for (let i = 0; i < bases.length && !found; i++) {
      const answer = takeAnswer(label(bases[i]), "rerun");
      if (answer) {
        answered[i].push(answer.k);
        found = true;
      }
    }
  }
  return answered;
}

// A script stage's result must look like script output: an integer exit_code, 0 to go on.
// This is not forgery-proof (an agent can still type a plausible result); it turns an agent's
// own refusal or improvisation into a visible stage failure instead of a gate ask that human
// guidance could never clear.
function scriptExit(stageLabel, result) {
  if (!Number.isInteger(result.exit_code)) {
    halt("stage_failed", stageLabel, {
      error: "the stage did not return the script's result (no integer exit_code)",
    });
  }
  if (result.exit_code !== 0) {
    halt("stage_failed", stageLabel, {
      error: result.error || `stage script exited ${result.exit_code}`,
    });
  }
}

function scriptFailed(stageLabel, result, ok) {
  if (result.error || !ok) {
    halt("stage_failed", stageLabel, { error: result.error || "stage script returned no result" });
  }
}

const UNCLASSIFIED_NOTE =
  "\n\n(Your previous answer could not be classified as continue, amend or abort: " +
  "please answer again.)";

// A gate ask: the asking stage stays cached; its answer is interpreted by a new stage. The
// interpret stage runs like a script stage (no role, A.script_model when set, else the parent's
// model): its prompt carries the question, the answer path and every rule, so it needs no
// role's system prompt. "unclear" asks the human again at the same gate; each answer k gets
// its own cached interpret-<ask>-<k> (a completed step), so a replay walks the same answers in
// order. A missing result is a failed stage (a usage limit, auth, a crash), never a re-ask:
// the engine must see it. Only an explicit "abort" cancels.
async function gate(base, phaseTitle, kind, question) {
  const askLabel = label(base);
  let note = "";
  for (;;) {
    const answer = takeAnswer(askLabel, "after");
    if (!answer) ask(askLabel, kind, question + note);
    const interpretLabel = `interpret-${askLabel}-${answer.k}`;
    const options = { label: interpretLabel, phase: phaseTitle, schema: INTERPRET_SCHEMA };
    if (SCRIPT_AGENT) options.agentType = SCRIPT_AGENT;
    if (SCRIPT_MODEL) options.model = SCRIPT_MODEL;
    const decision = await agent(interpretPrompt(askLabel, kind, question, answer.k), options);
    if (decision === null) halt("stage_failed", interpretLabel);
    if (decision.action !== "unclear") return applyDecision(decision, interpretLabel);
    note = UNCLASSIFIED_NOTE;
  }
}

function applyDecision(decision, interpretLabel) {
  if (typeof decision.guidance === "string" && decision.guidance.trim()) {
    guidance.push(decision.guidance);
  }
  if (decision.action === "abort") halt("cancelled", interpretLabel);
  return decision;
}

// `previous` is the plan of the run being re-planned (null on the first plan, and when a pinned
// plan is all there is: the prompt then points at plan.json instead). In a pinned run every call
// is a re-plan (the first plan is the pinned one), so it takes the amend model even with no
// previous plan.
async function planStage(previous) {
  for (;;) {
    const amend = previous !== null || A.plan_pinned;
    const plan = await stage(
      "plan",
      ROLES.planner,
      "Plan",
      PLAN_SCHEMA,
      () => planPrompt(previous),
      { model: amend ? PLAN_AMEND_MODEL : null },
    );
    if (!A.plan_gate) return plan;
    const question =
      "Approve this plan (continue), change it (amend, say how) or stop the task (abort)?\n" +
      canonical({ steps: plan.steps, acceptance: plan.acceptance });
    const decision = await gate("plan", "Plan", "plan_approval", question);
    if (decision.action === "continue") return plan;
    previous = plan;
  }
}

// All reviewers of round n in parallel. A reviewer's answered question re-runs the whole round in
// the new epoch. Only calls before the first changed call replay from cache: reviewers listed
// before the asking one replay; the asking one and those listed after it run live again (their
// prompts are unchanged, so this costs a re-run but changes nothing else).
async function reviewRound(n, plan, verifyNote) {
  const bases = ROLES.reviewers.map((slug) => `review-r${n}-${slug}`);
  const answered = takeReruns(bases);
  const labels = bases.map(label);
  const verdicts = await parallel(
    ROLES.reviewers.map((slug, i) => () => {
      const text = [reviewPrompt(plan, verifyNote), answersSection(answered[i])].filter((s) => s);
      return agent(text.join("\n\n"), {
        label: labels[i],
        phase: "Review",
        agentType: slug,
        schema: REVIEW_SCHEMA,
      });
    }),
  );
  const failed = verdicts.findIndex((v) => v === null);
  if (failed >= 0) halt("stage_failed", labels[failed]);
  const asking = verdicts.findIndex((v) => questionOf(v) !== null);
  if (asking >= 0) ask(labels[asking], "question", questionOf(verdicts[asking]));
  verdicts.forEach((v, i) => noteTestCounts(labels[i], head, v.checks));
  const findings = verdicts.flatMap((v, i) => v.findings.map((f) => `[${ROLES.reviewers[i]}] ${f}`));
  return { approved: verdicts.every((v) => v.verdict === "approve"), findings };
}

function roundLimit(configured) {
  return Math.max(1, configured);
}

// Rounds of check -> fix until the check passes. After `limit` failed checks a human decides:
// continue (a new epoch with extra_rounds or the configured limit) or amend (re-plan). The last
// failed check asks at once, without a fix after it, so the question lists the open items.
// The round budget and the label number are separate. The budget restarts per epoch: when an
// answered question re-runs a stage inside the loop, that round is round 1 of the new epoch's
// budget. The label number `n` never goes back within one pass, so labels stay unique; it
// restarts at r1 only when the loop is entered anew (after a gate, under a new epoch).
async function rounds({ name, phaseTitle, configured, check, fixKind, fixBase }) {
  let limit = roundLimit(configured);
  for (;;) {
    let last = null;
    let n = 0;
    for (let used = 0; used < limit; ) {
      n += 1;
      used += 1;
      let roundEpoch = epoch;
      last = await check(n);
      if (epoch !== roundEpoch) used = 1;
      if (last.passed) return last;
      if (used >= limit) break;
      roundEpoch = epoch;
      const fixed = await stage(fixBase(n), ROLES.implementer, phaseTitle, IMPLEMENT_SCHEMA, () =>
        fixKind(last.items, fixBase(n)),
      );
      head = fixed.head_sha;
      if (epoch !== roundEpoch) used = 1;
    }
    const question =
      `${name} did not pass after ${limit} round(s). Open items:\n` +
      last.items.map((item) => `- ${item}`).join("\n") +
      "\nContinue (optionally granting extra rounds), amend the plan, or abort?";
    const decision = await gate(`${name}-r${n}`, phaseTitle, "rounds_exhausted", question);
    if (decision.action === "amend") return null;
    limit = decision.extra_rounds > 0 ? decision.extra_rounds : roundLimit(configured);
  }
}

// The verify stage of a declared project, first in every review and QA check. A script stage:
// a non-zero script exit or a missing result is a stage failure; a red command is returned for
// the caller to fail the check with. null when the project declares no verify command.
async function verifyStage(base, phaseTitle) {
  if (!VERIFY_COMMAND) return null;
  const verified = await stage(
    base,
    SCRIPT_AGENT,
    phaseTitle,
    VERIFY_SCHEMA,
    () => verifyPrompt(base),
    { asks: false, model: SCRIPT_MODEL },
  );
  const stageLabel = label(base);
  scriptExit(stageLabel, verified);
  const ok = Number.isInteger(verified.command_exit_code) && Boolean(verified.log_path);
  scriptFailed(stageLabel, verified, ok);
  return verified;
}

function isRed(verified) {
  return verified !== null && verified.command_exit_code !== 0;
}

function reviewLoop(plan) {
  return rounds({
    name: "review",
    phaseTitle: "Review",
    configured: A.limits.review_rounds,
    // A red verify fails the round without calling the reviewers; rounds() then runs the fix.
    check: async (n) => {
      const base = `verify-r${n}`;
      const verified = await verifyStage(base, "Review");
      if (isRed(verified)) return { passed: false, items: verifyItems(verified) };
      const round = await reviewRound(n, plan, verifySection(base, verified, REVIEW_REUSE));
      return { passed: round.approved, items: round.findings };
    },
    fixKind: (items, base) => fixPrompt("review", plan, items, base),
    fixBase: (n) => `fix-r${n}`,
  });
}

function qaLoop(plan) {
  return rounds({
    name: "qa",
    phaseTitle: "QA",
    configured: A.limits.qa_rounds,
    check: async (n) => {
      const verifyBase = `verify-qa-r${n}`;
      const verified = await verifyStage(verifyBase, "QA");
      if (isRed(verified)) return { passed: false, items: verifyItems(verified) };
      const note = verifySection(verifyBase, verified, QA_REUSE);
      // The prompt names the epoch-free label, so a re-run's prompt stays unchanged.
      const base = `qa-r${n}`;
      const qa = await stage(base, ROLES.qa, "QA", QA_SCHEMA, () => qaPrompt(plan, base, note));
      lastQaLabel = label(base);
      noteTestCounts(lastQaLabel, qa.head_sha, qa.checks);
      return { passed: qa.gate === "green", items: qa.failures, head: qa.head_sha };
    },
    fixKind: (items, base) => fixPrompt("QA", plan, items, base),
    fixBase: (n) => `qa-fix-r${n}`,
  });
}

async function lifecycle() {
  let replan = !A.plan_pinned;
  let plan = null;
  for (;;) {
    outcome.review = null;
    outcome.gate = null;
    delete outcome.test_count_mismatches;
    if (replan) plan = await planStage(plan);
    replan = true; // any later amend re-plans, even from a pinned plan
    const setup = await stage("setup", SCRIPT_AGENT, "Setup", SETUP_SCHEMA, setupPrompt, {
      asks: false,
      model: SCRIPT_MODEL,
    });
    scriptExit(label("setup"), setup);
    scriptFailed(label("setup"), setup, Boolean(setup.head_sha));
    const implemented = await stage("implement", ROLES.implementer, "Implement", IMPLEMENT_SCHEMA, () =>
      implementPrompt(plan),
    );
    head = implemented.head_sha;
    if ((await reviewLoop(plan)) === null) continue;
    outcome.review = "approve";
    const qa = await qaLoop(plan);
    if (qa === null) continue;
    outcome.gate = "green";
    flagTestCounts(qa.head);
    // With a pinned plan (plan === null) the script cannot read plan.json, so the deploy agent
    // decides from that file whether a deploy is needed, and deployed:false is accepted there.
    const deploy = ROLES.deployer && (plan === null || plan.needs_deploy);
    if (deploy) {
      const deployed = await stage("deploy", ROLES.deployer, "Deploy", DEPLOY_SCHEMA, () =>
        deployPrompt(plan),
      );
      if (!deployed.deployed && plan !== null) {
        halt("stage_failed", label("deploy"), { error: "deploy reported deployed=false" });
      }
    }
    if (A.merge_strategy === "none") {
      // The caller merges: the base branch is never touched, no merge stage runs.
      outcome.merged = false;
      outcome.approved_head = qa.head;
      requireAnswersConsumed(lastQaLabel, "the completed run");
      return { status: "completed", stage: lastQaLabel, result: { ...outcome } };
    }
    const done = await mergeLoop(plan, qa.head);
    if (done !== null) return done;
  }
}

// Merge the QA-approved head. merge.sh's needs_human is a gate (merge_blocked): continue
// re-qualifies the branch with a fresh QA loop in the new epoch and merges its head; amend
// re-plans (null); abort cancels.
async function mergeLoop(plan, approvedHead) {
  let mergeHead = approvedHead;
  let blocked = null;
  for (;;) {
    const mergeLabel = label("merge");
    const buildPrompt = () => mergePrompt(mergeHead, blocked);
    const merged = await stage("merge", SCRIPT_AGENT, "Merge", MERGE_SCHEMA, buildPrompt, {
      asks: false,
      model: SCRIPT_MODEL,
    });
    scriptExit(mergeLabel, merged);
    if (merged.needs_human) {
      // merge.sh prints needs_human only together with a non-empty reason.
      if (typeof merged.reason !== "string" || !merged.reason.trim()) {
        halt("stage_failed", mergeLabel, {
          error: "the stage did not return the script's result (needs_human without a reason)",
        });
      }
      const question =
        `Merging ${A.branch} into ${A.base_branch} is blocked: ` +
        merged.reason +
        "\nContinue (re-run QA on the branch, then merge again), amend the plan, or abort?";
      blocked = merged.reason;
      const decision = await gate("merge", "Merge", "merge_blocked", question);
      if (decision.action === "amend") return null;
      // Deliberately no deploy before the second merge: the new QA pass qualifies the new head.
      const qa = await qaLoop(plan);
      if (qa === null) return null;
      mergeHead = qa.head;
      flagTestCounts(qa.head);
      continue;
    }
    scriptFailed(mergeLabel, merged, Boolean(merged.merge_sha || merged.pr_url));
    if (merged.merge_sha) outcome.merge_sha = merged.merge_sha;
    if (merged.pr_url) outcome.pr_url = merged.pr_url;
    requireAnswersConsumed(mergeLabel, "the completed run");
    return { status: "completed", stage: mergeLabel, result: { ...outcome } };
  }
}

try {
  return await lifecycle();
} catch (err) {
  if (err instanceof Halt) return err.value;
  throw err;
}
