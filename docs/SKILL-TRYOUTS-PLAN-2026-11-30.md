# Skills that are tried before you see them

*Plan, 2026-11-30. Written against master v1.627.0. Nothing here is built yet.*
*Idea borrowed from `sybil-solutions/skill-distill` (MIT): a strong model teaches a
skill, a model runs it on a fresh copy of the work, the result is compared with
the original, the skill is fixed where the try went wrong, and it runs again.*

## What changes for the user, in one paragraph

Today, when Iron Jarvis sees the same kind of task three times, the night review
writes a skill draft and leaves it in Improvements. Nobody has checked that the
draft works. After this plan, the night review **tries the draft three times on
a copy of the work** before it shows it, fixes the step where a try went wrong,
and the suggestion says what happened, counted from the record:

> **Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3.**

If the user has a model on their own PC or network, the night review also tries
it there, and the suggestion can offer: **"Your own model (qwen3-coder on this
PC) did this 3 of 3. Use it for this task next time?"** That is free work that
stays on the PC.

The user sets nothing up, learns no new page and answers only Yes or No, as now.

## Why this is worth building (north star)

- **1. Trustworthy before helpful.** A suggestion stops being "here is a skill" and
  becomes "here is a skill that did the job 3 of 3", and every count comes from
  the ledger, never from what the model said.
- **2. Local stays local.** The tries run on copies kept in the state home, on
  the model the original work used or on the user's own model. Nothing goes to
  a provider the user did not choose.
- **6. Gets better with use.** This is the next step of leap 5 (self-improvement)
  and leap 3 (memory that compounds): each good job teaches a skill, and the
  skill is shown to work.
- **8. Many workers, one accountable Jarvis.** A strong model teaches and a
  cheaper or local model does the repeat work, the same split the team-talks
  trial found works (local model works, cloud reviews in one call).

It connects what is already there instead of adding a page: the repeat detector
(`learning/repeats`), the night review (`improve/night_review`), the draft check
(`skills/draft_check`), rehearsals (`tools/rehearsal*`), the council's per-copy
folders and shared check (23-a), and Improvements.

## Do-nothing check (the user's machine as it is)

- The night review runs only when the user turned it on (`config.night_review is
  True`; `None` means not answered yet, and nothing is spent). **A user who never
  answered the night review offer sees no change.** That is the right default:
  tries spend model time.
- With the night review on and no local model: drafts arrive one night later than
  now at most, carry the "Tried 3 times" line, and any that failed every try say
  so plainly.
- With a local model set up: the same, plus the "Use it next time?" offer on
  drafts the local model did 3 of 3.
- Check on the packaged app for every release: open Improvements with an
  existing waiting draft (made before the release). It must show unchanged, with
  no "Tried" line, never a made-up one.

## How a try works (the parts every release shares)

1. **The task and the starting point.** A draft comes from three or more units
   (`repeats.Unit`). The newest unit is the reference: its request words (masked,
   as now), the files it read and the file it wrote (from the ledger's tool rows:
   a tool that writes a file reports its absolute path).
2. **A practice copy.** The files the reference read are copied into
   `<state home>/tryouts/<draft id>/<attempt>/`, as they are now. A file that is
   gone ends the try, in words ("The file the task read last time is gone, so it
   was not tried."). The copy is removed when the attempt is judged, and every
   copy is removed when the draft is answered.
   Coding tasks use the council's per-attempt folder (23-a, `harness/council.py`), starting from the
   commit the reference started from.
3. **The run.** One agent run per attempt, with the request words, the draft
   skill loaded, the practice folder as its workspace and a **rehearsal on the
   run** (`options.rehearsal_id`). The rehearsal gate already holds every send,
   every app action and every side door. The one change: **a write inside the
   practice folder runs for real** (a new allowed scope in `tools/rehearsal.holds`,
   keyed on the run's own practice folder and nothing else), so there is a result
   to compare. A write anywhere else is held, as in any rehearsal.
   `rehearsal.holds(tool)` decides by the tool alone today, so the exception
   sits in `registry.invoke` beside the rehearsal check: it lets a call through
   only when the tool declares `workspace_paths` (the same names
   `Tool.rehearsal_preflight` reads) and every one resolves inside the run's
   practice folder. A tool that declares no paths stays held (fail safe).
   `tests/test_leap06a_gate.py`'s reviewed list gets the one new entry.
4. **Three attempts per version.** One lucky run proves nothing. Attempts run one
   at a time inside the night window, bounded, cancelled by Emergency stop.
5. **The comparison, by code first.** Before judging any attempt, the checks run
   on the reference's own result. **A check that fails on the reference is
   dropped, never used.** The checks are by code where they can be: the output
   file exists, is the same kind, has the same sheets/columns/headings, a row
   count within 10 percent, the build or tests pass for code (the council's "same
   check"). Then **one judging call** on the model the reference used reads the
   reference result and the attempt result and answers, in JSON
   (`core/jsonish.loads_object`): `matched: yes/no`, and the first step where it
   went differently. That model already saw this data, so nothing new leaves the
   PC.
6. **The line on the suggestion** is built from the counts by code, in the
   style of `checked_line`: "Tried 3 times on a copy of your files. It did the
   job the way you did, 2 of 3. The third time it did not add the totals row."

## Releases

One release at a time, each shipped and checked before the next starts
(the owner's 2026-11-23 rule).

### Release A: tried before it is shown

- **The user notices:** new skill suggestions in Improvements carry the
  "Tried 3 times …" line. A draft that failed every attempt still shows, with
  "Tried 3 times on a copy of your files. It did not finish the job any time:
  …", so nothing is hidden.
- **The user does:** nothing new. Yes and No work as now.
- **Built:** a `tryout` row in the night review's `PROPOSERS`, after `repeat`.
  It takes one waiting draft that has no tryout yet, runs the three attempts on
  the draft's own model (the newest unit's provider, model and account, through
  `improve/budget.may_spend`, inside `local_only_scope` when any unit was Local
  only), and writes the result onto the proposal (`SkillProposalRecord`, an
  additive `tryout_json`). A night cut off mid-attempt saves where it was and the
  next night carries on.
- **As built (v1.628.0), four calls made while building:**
  1. A draft that **cannot be tried** (its task ran commands, its files are
     gone, too large, unreadable) gets **no line** on its card. The night's
     record keeps why (calm: nothing for the owner to do about it).
  2. Such a run draft **follows "Approve learned skills automatically" as
     before**: there is no tryout to wait for. D4 applies to tried drafts.
  3. **Refine drafts** (an improvement to an existing skill) are not tried
     in A; they move to B, which has the fix loop they need.
  4. **Every model step of a try counts** against the night's limit, which
     is never passed (the independent review's finding). At the default
     limit of 6 the three tries take a few nights; the card shows its line
     once they are done. A try the limit cut short counts neither way.
- **Done when:** a test with a scripted model and the real night review, served
  routes and default switches shows three attempts in the ledger, the card line
  counted from them, the practice folder gone afterwards, and a send tool held.
  Mutations that must go red: let a held write outside the folder run; read the
  line from the model's words; skip the reference check.

### Release B: fixed where it went wrong

- **The user notices:** a draft that missed in an attempt is shown after the
  night review fixed it and tried it again. The line says both: "First version: 1
  of 3. After a fix to step 3: 3 of 3."
- **The user does:** nothing.
- **Built:** after a version with a miss, one call on the draft's model gets the
  first differing step (from the judging call) and both traces, and rewrites only
  that part of the skill. The rewrite passes the same one door
  (`_checked_mint`, so the draft check runs again), then three more attempts. At
  most **two fixes** per draft, then it is shown with what it scored. A fix that
  scores lower than the version before is dropped and the earlier version kept.
  The skill may not contain the reference's finished output (a check: no line of
  the reference result appears in the skill), only steps, decisions, traps and
  checks.
- **Done when:** a scripted model that misses step 3, then fixes it, gives the
  two-line card. Mutation: keep a worse fix.
- **As built (v1.631.0), calls made while building:**
  1. The fixing call answers with the step's exact text and its rewrite,
     and **code** makes the replacement, so "only that part" is enforced,
     not asked for. An answer that names no step as written is no fix.
  2. "Lower than the version before" is compared as a share of the judged
     tries; a fix that could not be judged at all is not kept.
  3. After a fix that did worse, the draft is shown (no second fix from the
     same miss).
  4. **Refine drafts are not tried after all**: their work is the work where
     the skill did badly, so there is nothing to match. This corrects
     release A's note 3.
  5. The fix call counts toward the night's limit like every other call. At
     the default limit a draft with two fixes takes about a week of nights.

### Release C: your own model can do this

- **The user notices:** when a model on the PC or the user's own network is set
  up (`providers.local.is_local_provider`), a suggestion can say "Your own model
  (name, on this PC) did this 3 of 3. Use it for this task next time?" with
  **Yes, use it** and **Not now**.
- **The user does:** one Yes, if they want it.
- **Built:** after a draft reaches 3 of 3 on its own model, three more attempts
  on the user's own model (free, no budget call; never a cloud model). On Yes,
  the skill's frontmatter records that model for this task, and the router uses
  it when this skill is loaded. The choice goes in the change journal with Undo.
  Under 3 of 3, no offer (the card can say "Your own model did it 1 of 3").
- **Done when:** with a scripted local provider at 3 of 3 the offer shows, and
  Yes changes which model the next matching task uses; at 2 of 3 there is no
  offer. Mutation: offer on 2 of 3.
- **As built (v1.633.0), calls made while building:**
  1. **The owner chose "Chat and tasks"**: Yes applies to a chat message and
     to a task the skill fits BEST (the same matcher that names skills to the
     model), in both chat paths. A coding session, a "/" pick and a task that
     names its own model are never switched.
  2. The offer shows **once the skill is added** (a model choice for a skill
     that does not exist yet means nothing); the draft card carries the
     "Your own model … did it k of n." sentence before that.
  3. The judging of the own model's tries stays on the work's own model
     (D3) and is counted; the own model's own steps are free and not counted.
  4. The choice is two keys in the skill's own file, so Undo is the same
     "put the skill back" every skill change has.
  5. A model that is switched off when a message arrives is simply not used:
     the turn keeps its usual model.

### Release D (later, needs a yes): teach from Claude Code and Codex sessions

- **The user notices:** from a Claude Code or Codex chat in the chat list, one
  menu item, **Teach this to Iron Jarvis**. The suggestion arrives after the next
  night review, tried as in A to C.
- **Built:** the "other tools chats" readers (v1.530.0) already read these
  sessions. A chosen session becomes a reference with no three-days rule (the
  user picked it). This is the closest match to skill-distill itself.

## Decisions for the owner (recommended answer first)

- **D1. Should a draft that failed every attempt still be shown?**
  Recommended: yes, with the plain line. Hiding it would hide work.
- **D2. Should tries run only in the night review?**
  Recommended: yes. They take minutes of model time, and the night review
  already has the budget, the idle check and the Local only rules.
- **D3. Which model judges?**
  Recommended: the reference's own model. It already saw the data, so no new
  provider and no new cost line.
- **D4. Should auto-approved run drafts ("Add learned skills automatically") wait
  for their tryout?**
  Recommended: yes, and be kept only at 3 of 3. Otherwise they stay waiting
  with the line.
- **D5. Should Release D be built?**
  Recommended: yes, after C, as its own decision.

## Risks and what would show them

- **Night window too short.** Three attempts of a long task may not fit. The night
  carries on the next night (as cut-off passes already do). If drafts wait more
  than three nights, the result counts would show it.
- **A copy is not the real thing.** A task that read a mailbox or a web page is
  never a draft (low trust is left out), so most drafts are file or code tasks.
  Some still read state outside the copy (an app). Those reads run for real and
  are read-only; the card says "read from <app> as it is now".
- **The judge says "matched" too easily.** Code checks come first and a judge
  "yes" never outweighs a failed code check. Release A measures this on drafts
  the owner already answered: a draft they rejected should rarely score 3 of 3.
- **Disk.** Copies of large files. Bound at 500 MB per draft; above it the try
  is skipped, in words.
