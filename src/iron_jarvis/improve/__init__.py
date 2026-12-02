"""IT IMPROVES ITSELF (build-out plan Stage 1 row R1.8, idea 17 "The night
review", phase 17-a; ``docs/next-leaps/05-it-improves-itself.md``).

Three pieces live here and are built once for ideas 17 to 21:

* :mod:`.budget`: THE ONE answer to "may a background model request be made
  now?" (``may_spend``). Never pay per use, never Local only material to a
  model off this network, never the demo model, never an account at its
  limit or at 70% or more of a window, never under Emergency stop, and never
  past the night's cap (``night_review_requests``, default 6, kept in
  ``<home>/night-review.json`` so a restart does not reset it). Every
  suggestion maker the night review runs asks it, right before it sends.
* :mod:`.night_review`: the review itself. Each night, inside the night
  window, while Iron Jarvis is idle, ONE pass gathers yesterday's shortfalls
  from the records (never a model), matches each to its suggestion maker
  (``PROPOSERS``), runs them one at a time through the budget on the model
  that did the work (pinned, no failover, marked as background work), keeps
  the night's record (:class:`.models.NightReviewRecord`, table
  ``nightreview``) and rings ONE bell row when it made something. It is
  OFFERED ONCE on Improvements (D-17.1): until the owner says yes
  (``config.night_review`` is ``None``) nothing is spent.
* :mod:`.results` and :mod:`.metrics` (18-a, build-out plan R2.8, idea 18
  "Proof that a change helped"): THE RESULT OF A CHANGE THE OWNER ACCEPTED.
  The rows (:class:`.models.ChangeResultRecord`, table ``changeresult``) are
  made by READING the stores (accepted coach changes, approved skill drafts,
  accepted working habits), measured from the records by rules fixed in
  code (``metrics``: the split at the accept, at least 5 tasks a side, a
  move of 20 points for a verdict, exactly), at the end of each night review
  pass and once a day otherwise. Shown under the waiting suggestions on
  Improvements and to chat (``change_results``); never acted on. Ideas 19,
  20 and 21 (and 18-c) register their kinds there.
* :mod:`.morning_line` and :mod:`.tools` (17-b, R3.22): the morning line
  under the next chat reply after the night's bell row rang ("3 suggestions
  from last night", once, only while the bell row is unread), the phone's
  one count-only message (off until ``night_review_phone`` is turned on),
  and ``night_review_run`` (a card every time: the night's review now,
  under the same budget).

* :mod:`.undo_change` (18-b, R3.24): a result that may be making things
  worse says so, with Undo this change and Keep it. The ONE place an
  accepted change is undone, reached ONLY through its route
  (``POST /changes/results/{id}/undo``), by the kind's own way back, refused
  when the target changed since, journalled where a journal exists.

SUGGEST, NEVER ACT: every suggestion the review makes waits in Improvements
for the owner's Accept, through the suggestion's own route. Nothing here
accepts, applies or deletes anything by itself: a worse result only changes
words and buttons, and only the owner's press undoes a change.

The modules are imported by their own names (``from iron_jarvis.improve
import night_review``); this package re-exports nothing, so no function ever
shadows its module (the v1.254.0 trap).
"""
