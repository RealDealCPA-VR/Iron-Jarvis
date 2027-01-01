# Routes without a screen

Wave 6 of the chat-first plan (`docs/CHAT-FIRST-PLAN-2026-11-04.md`, Part C and
decision D6, approved as recommended): nothing is orphaned without a reason
written down. This page is that list. Written for v1.439.0, 2026-11-06.

## How the list was made

1. Every route the daemon registers (`create_app(...).routes`: 629 with the
   framework's own before this wave, 620 after it).
2. Every place that could call one: the dashboard (`dashboard/app`,
   `components`, `lib`), the desktop app (`desktop/*.js`), the browser add-on
   (`extensions/chrome/src` and its build file), and the CLI
   (`daemon/cli.py`, `daemon/client.py`). String literals were read with their
   constants, small path helpers (`${base(id)}/commit`), the daemon's address
   (`${API_BASE}/...`) and a run-time last segment (`/goals/${id}/${verb}`)
   expanded; comments were left out.
3. Each route with no caller found was then checked BY HAND (method included:
   a `GET` and a `DELETE` of the same path are two routes), and given one
   decision:
   - **REMOVE**: a leftover of the removed round table, or an older copy of a
     current route. Its handler, and anything only it used, is gone.
   - **KEEP**: it has a caller outside these clients (Slack, an OAuth
     provider, a remote agent, an MCP client), it is a documented API or a
     probe, or it is used headlessly. The reason is in the row.
   - **KEEP (group D)**: a feature Wave 6 group D is reconnecting to a screen.
   - **KEEP (unsure)**: nothing calls it and it is not clearly dead; the row
     says why it was not removed. These are the owner's to decide.

`tests/test_wave6_dead_code_v14390.py` keeps this honest: every registered
route must have a caller by the rule in step 2 OR a row here; every KEEP row
must still be registered; every REMOVE row must be gone (404/405). A new route
nobody calls fails that test until it has a row.

**What the check cannot see.** It reads paths, not methods, so where two
methods share a path (`GET` and `DELETE /goals/{id}`), or a run-time last
segment could be anything (`/workflows/runs/${id}`), it counts the route as
called. It can miss an orphan; it never invents one. Rows marked "(by hand)"
are routes the check counts as called that have no caller.

## The table

| Method | Route | Decision | Reason |
|---|---|---|---|
| GET | `/agents/threads` | REMOVE | Round-table leftover: the Agents page's room list (ThreadRail), gone from the dashboard since v1.308.0. |
| POST | `/agents/threads` | REMOVE | Round-table leftover: made a room from the Agents page. Chat @-mentions make their rooms through `POST /chat/panel` (`AgentThreads.for_chat`). |
| PUT | `/agents/threads/{thread_id}/participants` | REMOVE | Round-table leftover: re-seat a room by hand. A project room still follows its team through `PUT /projects/{id}/team` (`world.sync_room`). |
| DELETE | `/agents/threads/{thread_id}` | REMOVE | Round-table leftover (D6: "remove those routes"). Deleting a project still hands its rooms back to General. |
| POST | `/agents/threads/{thread_id}/say` | REMOVE | Round-table leftover: one speaking round from the Agents page. Rounds still run from chat (`POST /chat/panel`), the phone and remote inbound. |
| POST | `/agents/threads/{thread_id}/remember` | REMOVE | Round-table leftover (D6). A chat's own Remember (`POST /chat/threads/{id}/remember`) is unchanged. |
| POST | `/projects/{project_id}/world/room` | REMOVE | Round-table leftover: opened a project's round table (the removed RoundTable). `world.ensure_room` and `NoTeamError` went with it. |
| GET | `/providers` | REMOVE | Older copy of `GET /health`'s `providers` (the same `_visible_providers()` list). |
| POST | `/providers/endpoint-models` | REMOVE | Older copy of `POST /connections/endpoints/models` (the Connections form's "Fetch available models"). `discovery.list_endpoint_models`, which only it used, went with it. |
| GET | `/openapi.json` | KEEP | FastAPI's own API description; the auth layer exempts it as a documented developer door. |
| GET | `/docs` | KEEP | FastAPI's own API browser (developer use). |
| GET | `/docs/oauth2-redirect` | KEEP | Part of FastAPI's API browser. |
| GET | `/redoc` | KEEP | FastAPI's own API reference (developer use). |
| GET | `/mcp` | KEEP | Iron Jarvis's MCP server: the CLIs in Build terminals and the Code view's tools call it (by hand: the check counts a placeholder address as a caller). |
| POST | `/mcp` | KEEP | The same MCP server (by hand, as above). |
| DELETE | `/mcp` | KEEP | The same MCP server: ends an MCP session (by hand, as above). |
| GET | `/starts/kinds` | KEEP | Leap 05-b: which kinds of signal can start a rule now, with the words and the page that sets each up (`triggers/readiness.kinds`) and `GET /triggers`' three readings. Chat's `reflex_create` and `start_list` read the same table in the daemon; the Rules page's rows read `GET /triggers`. For a script or another app asking what is set up. |
| POST | `/comm/slack/events/{name}` | KEEP | Slack calls it (Events API). |
| POST | `/agents/remote/{name}/inbound` | KEEP | A remote agent calls it to message back (token-checked). |
| POST | `/peers/pair` | KEEP | Another computer running Iron Jarvis calls it to pair, with the six-digit code this one shows (v1.497.0; checked by the code). |
| POST | `/peers/unpair` | KEEP | A paired computer calls it when it removes the pairing, so this one removes its side too (v1.497.0; checked by that peer's own token). |
| POST | `/peer/v1/allows` | KEEP | The peer door (next leaps 41-a): a paired computer calls it when its card's switches change, so this card's "lets this computer" line is right (`peers/link.tell_allows`; checked by that peer's own token, a cache only, never a permission). |
| POST | `/peer/v1/answer` | KEEP | The peer door (next leaps 41-b): a paired computer's person answers a question a task it sent asked while it runs here (`peers/link.answer`, from that computer's question card; checked by that peer's own token and its "Send me tasks" switch, and taken only for that computer's own waiting question, `agents/remote_ask.take_answer`). |
| GET | `/peer/v1/load` | KEEP | The peer door (next leaps 42-b): a paired computer's daemon asks how busy this computer is before it sends a queued task (`assignments/pool._load_of`, at most once per pace and only while such a task waits); checked by that pairing's own token and its "Send me tasks" switch. This computer's own work is taken off the free slots first (`pool.load_here`). |
| POST | `/peer/v1/hand-over` | KEEP | The peer door (next leaps 41-c): a paired computer hands this one a whole chat, its history and its files' names, sizes and hashes (`agents/hand_over.send_chat` via `peers/link.hand_over`); checked by that pairing's own token and its "Hand me a whole chat" switch (`peers/hand_over_door`). |
| PUT | `/peer/v1/hand-over/{hid}/files/{n}` | KEEP | The peer door (next leaps 41-c): one piece of one file of that hand-over, hashed (`peers/link.hand_over_piece`); the same token and switch, every piece. Nothing starts until every file arrived whole. |
| GET | `/peer/v1/models` | KEEP | The peer door (next leaps 42-a): a paired computer's daemon asks it which of this computer's models it may use (`peers/model_relay.sync`); checked by that pairing's own token and its "Use my models" switch. |
| POST | `/peer/v1/models/{server_id}/v1/chat/completions` | KEEP | The peer door (next leaps 42-a): a paired computer's daemon sends one model call to a model server on this computer's network (`peers/model_relay.PeerRelayAdapter`); checked by that pairing's own token and its "Use my models" switch. |
| GET | `/peer/v1/hardware` | KEEP | The peer door (next leaps 43-c): a paired computer's daemon reads this computer's own model servers and its memory and free space, for its model library's server menu (`peers/library_door.refresh`, from `model_relay.sync`); checked by that pairing's own token and its "See and manage my models" switch. |
| GET | `/peer/v1/library/{server_id}` | KEEP | The peer door (next leaps 43-c): a paired computer's daemon reads the library of one of this computer's own model servers (`peers/library_door.view`); the same token and switch. |
| POST | `/peer/v1/library/{server_id}/{press}` | KEEP | The peer door (next leaps 43-c): a paired computer's daemon asks for a size, a download, a load, an unload, a removal card or a removal on one of this computer's own servers (`peers/library_door.preview` / `download` / `act` / `remove_card`); the same token and switch; done and recorded here as asked by that computer. |
| GET | `/peer/v1/library/downloads` | KEEP | The peer door (next leaps 43-c): a paired computer's daemon reads the downloads running here, which of them it asked for marked (`peers/library_door.downloads`); the same token and switch. |
| POST | `/peer/v1/library/downloads/{download_id}/cancel` | KEEP | The peer door (next leaps 43-c): a paired computer's daemon cancels a download it asked for here, and none other (`peers/library_door.cancel`); the same token and switch. |
| GET | `/peer/v1/code/folders` | KEEP | The peer door (next leaps 12-c): a paired computer's daemon asks which folders this computer lets it start coding work in, each by name and the last two parts of its path, never the path (`harness/peer_code.read_folders` via `peers/link.code_folders`, from the phone's `/code ... on <computer>` or the phone chat's `code_start`); checked by that pairing's own token and its "Start coding work here" switch. |
| POST | `/peer/v1/code` | KEEP | The peer door (next leaps 12-c): a paired computer's daemon asks for one card's facts (`check`) or, after its person pressed Start on that card, keeps ONE night task here with exactly the card's words (`harness/peer_code._card` / `start` via `peers/link.code`); the same token and switch, a folder on that switch's list as it is now, and every check a night task gets. |
| GET | `/doctor` | KEEP | The headless doctor (the readiness and Settings views read the same checks in-process); probes and support use it. |
| POST | `/diagnostics/ui-fault` | KEEP | Track 0 unified diagnostics: records a scrubbed dashboard UI error into the local fault store (`core/faults.record_fault`), PC-only. |
| GET | `/metrics` | KEEP | Headless twin of `ironjarvis metrics`. Its last screen was the Overview's HealthCard, removed in this wave. |
| GET | `/ui/visits` | KEEP | The redesign's measurement read of page opens (`docs/redesign/REPORT.md`, S0). |
| GET | `/guide/search` | KEEP | The Guide's inspection surface (searches the bundled docs the Guide answers from). |
| GET | `/guide/ground` | KEEP | The Guide's inspection surface (the grounding a Guide answer would get). |
| GET | `/assignments/{assignment_id}` | KEEP | The single read of the assignments API (the list, create, cancel, unblock and retry have screens). |
| GET | `/coach/proposals` | KEEP | The coach's cross-agent list; each agent's card reads its own through `GET /agents/{name}/coach`. |
| GET | `/media/jobs` | KEEP | Headless read of the media job queue; the chat gets a finished job's line from the daemon itself. |
| POST | `/browser/recordings` | KEEP | v1.458.0: save a task recorded in the browser as a skill, for a script. The add-on saves the same way through its panel socket (`record_save`), which ends in the same function (`browser/recording.save_and_publish`). |
| GET | `/media/jobs/{job_id}` | KEEP | Headless read of one media job (as above). |
| GET | `/agents/{name}/face` | KEEP | One agent's face override; the pages read all of them from `GET /agents/faces`, and `PUT`/`DELETE` of this path have screens (by hand). |
| PATCH | `/plugins/{kind}/{item_id}/reach` | KEEP | Plug-in plan P6: adjust or approve a plug-in's reach level (`sealed` / `may_reach` / `this_pc`); headless / approval-card API backed by `kits/reach.py`. |
| POST | `/plugins/export` | KEEP | Plug-in plan P8: export a privacy-scrubbed portable bundle folder (`kits/bundle.py`); called from chat or headless scripts. |
| GET | `/microapps/thread/{thread_id}` | KEEP | Option B sealed interactive views: lists persisted micro-apps attached to a saved chat thread for canvas restoration, scripts, and diagnostics (`routes/microapps.py`, PC-only). |
| POST | `/webhooks/{slug}/test` | KEEP | v1.807.0 webhook diagnostics API: triggers a safe synthetic test delivery for an outbound webhook or readiness check for an inbound webhook (secret-redacted, SSRF-checked; pinned by `tests/test_c1_ext_mcp.py` and `tests/test_c1_wire.py`). |
| GET | `/phone/sessions/{thread_id}/deliverables/file` | KEEP | v1.807.0 walk-away remote file download: streams a sanitized, workspace-confined deliverable file for a paired phone or remote client (built dynamically via `dashboard/lib/v1806Client.ts:phoneDeliverableDownloadUrl`; honors `Local only` fail-closed and path confinement; pinned by `tests/test_c1_devices_bridge.py`). |
| POST | `/capability/misses/{group_id}/note` | KEEP | Next leaps 20-a: "Keep as a note for the next version" on a thing you asked for that Iron Jarvis can't do yet. Pressed from its Improvements item, and by chat's `suggestion_answer`, through the path the daemon writes into the item (`inbox/collect.missing_item`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. |
| POST | `/schedules/offers/{offer_id}/accept` | KEEP | Next leaps 19-b: Accept on an offer to run a repeated task by itself (two presses; it makes the schedule). Pressed from its Improvements item, and by chat's `suggestion_answer`, through the path the daemon writes into the item (`inbox/collect.offer_item`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. |
| POST | `/schedules/offers/{offer_id}/decline` | KEEP | Next leaps 19-b: Decline on that offer (final for the task). Same path written by the daemon into the item as Accept. |
| POST | `/schedules/offers/{offer_id}/rehearse` | KEEP | Next leaps 19-b: Rehearse on that offer (06-a's rehearsal of the schedule Accept would make, not saved). Same path written by the daemon into the item, checked by the page against `lib/improvements.REHEARSE_PATH`; chat reaches it through the `rehearse` tool, kind `offer`. |
| POST | `/skills/proposals/{proposal_id}/own-model/accept` | KEEP | The skill tryouts plan, release C: "Yes, use it" on the offer to use the owner's own model for an added skill. Pressed from its Improvements item (and by chat's `suggestion_answer`) through the path the daemon writes into the item (`inbox/collect.own_model_item`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. |
| POST | `/skills/proposals/{proposal_id}/own-model/decline` | KEEP | Release C: "Not now" on that offer (final for the skill). Same path written by the daemon into the item as Accept. |
| POST | `/work-record/run-recaps/on` | KEEP | Next leaps 14-b: "Turn it on" on the one-time offer to recap agent runs. Pressed from its Improvements item through the path the daemon writes into the item (`inbox/collect.run_recaps_item`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. Chat changes the setting itself (`work_recaps_runs`). Pinned by `tests/test_next_leaps_14b_run_recaps.py`. |
| POST | `/work-record/run-recaps/decline` | KEEP | 14-b: "Not now" on that offer (final; Settings can still turn it on). Same path written by the daemon into the item as Turn it on. |
| POST | `/notices/{which}/on` | KEEP | Next leaps 03-c: "Turn it on" on the one-time offer to suggest follow-ups from your mail (`which` = `mail`) or meetings coming up (`calendar`). Pressed from its Improvements item through the path the daemon writes into the item (`inbox/collect.notice_offer_item`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. Chat changes the setting itself (`notice_mail`, `notice_calendar`). Pinned by `tests/test_work_notices_outside.py`. |
| POST | `/notices/{which}/decline` | KEEP | 03-c: "Not now" on that offer (final; Settings can still turn it on). Same path written by the daemon into the item as Turn it on. |
| GET | `/skills/teach` | KEEP (unsure) | The skill tryouts plan, release D1: whether one chat was taught ("none" / "waiting" / "taught"). The Teach item answers in the daemon's own words after a press; showing the state before a press, and Take back, on the menu is a follow-up. Pinned by `tests/test_skill_tryouts_d1.py`. |
| POST | `/skills/teach/withdraw` | KEEP (unsure) | Release D1: take a teach request back before the night review writes the skill. Same follow-up as above for its button; pinned by `tests/test_skill_tryouts_d1.py`. |
| POST | `/capability/misses/{group_id}/decline` | KEEP | Next leaps 20-a: "Not needed" on the same item, pressed the same way (as above). |
| GET | `/capability/misses/{group_id}/note-text` | KEEP | Next leaps 20-c: "Copy for the makers" on a kept note ("Asked for, not in Iron Jarvis yet"): the request, its count and the lookup's own words only (`capability_search/misses.note_text`). The page reads the path the daemon writes into the item (`inbox/collect.noted_item`, `extra.note_path`; the page checks it against `lib/improvements.NOTE_TEXT`), and chat gives the same text through `suggestion_list` with `note`, so no client holds the path as a literal. Pinned by `tests/test_next_leaps_20c_note.py`. |
| POST | `/capability/misses/{group_id}/build` | KEEP | Next leaps 20-c: "Build it tonight" on a kept note, offered only with a source folder named: ONE fix to Iron Jarvis itself queued with ONE night task through 21-b's checks (`improve/self_fix.build_from_note`), refused (409) in one sentence otherwise. Pressed from the item's own accept (the path the daemon writes, checked against `lib/improvements.DECISION_PATHS`) and by chat's `suggestion_answer` after its card. Pinned by `tests/test_next_leaps_20c_note.py`. |
| POST | `/capability/went-wrong/{group_id}/note` | KEEP | Intent-first release 6: "Keep as a note for the next version" on a request that went wrong. Pressed from its Improvements item, and by chat's `suggestion_answer`, through the path the daemon writes into the item (`inbox/collect`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. Pinned by `tests/test_intent_learns_if6.py`. |
| POST | `/capability/went-wrong/{group_id}/decline` | KEEP | Intent-first release 6: "Not needed" on the same item, pressed the same way (as above). |
| POST | `/capability/examples/{example_id}/forget` | KEEP | Intent-first release 6: "Forget this" on a way you asked for something (How you ask for things). Pressed from its Improvements item, and by chat's `suggestion_answer` (on an approval card), through the path the daemon writes into the item (`inbox/collect`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. Pinned by `tests/test_intent_learns_if6.py`. |
| POST | `/capability/examples/forget-all` | KEEP | Intent-first release 6: "Forget all" on the same group (it asks twice), pressed the same way (as above). |
| POST | `/changes/results/{result_id}/undo` | KEEP | Next leaps 18-b: "Undo this change" on a result of an accepted change that may be making things worse. Pressed from its result on Improvements, and by chat's `suggestion_answer` (answer `undo`), through the path the daemon writes into the result (`improve/undo_change.answers`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. The ONLY caller of the undo (`tests/test_next_leaps_18b_undo.py`). |
| POST | `/changes/results/{result_id}/keep` | KEEP | Next leaps 18-b: "Keep it" on the same result, pressed the same way (answer `keep`). |
| POST | `/problem-reports/{fp}/send` | KEEP | Problem reports 2c: "Send to the Iron Jarvis team" on a problem Iron Jarvis could send to its team (it answers the GitHub page to open). Pressed from its Improvements item through the path the daemon writes into the item (`inbox/collect.report_item`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds the path as a literal. Chat refuses it and opens Improvements. |
| POST | `/problem-reports/{fp}/dismiss` | KEEP | Problem reports 2c: "Not now" on the same item, pressed the same way (and by chat's `suggestion_answer`). |
| POST | `/self-fixes/{fix_id}/queue` | KEEP | Next leaps 21-a and 21-b: "Fix it tonight" on a fix to Iron Jarvis itself. While a D-21.1 gate holds it is refused (409) with that gate's one sentence, shown on the item before any press (the page's button is disabled; chat's `suggestion_answer` refuses in the same words). With every gate met (21-b) it queues ONE night task in the checked source folder (`improve/self_fix.queue`). The path is the one the daemon writes into the item (`inbox/collect.self_fix_item`; the page checks it against `lib/improvements.DECISION_PATHS`), so no client holds it as a literal. Pinned by `tests/test_next_leaps_21a_self_fix.py` and `tests/test_next_leaps_21b_queue.py`. |
| POST | `/self-fixes/{fix_id}/decline` | KEEP | Next leaps 21-a: "Not now" on the same item, pressed the same way (and by chat's `suggestion_answer`); the same failures are not asked about again that week. |
| POST | `/self-fixes/{fix_id}/keep` | KEEP | Next leaps 21-b: "Keep the branch" on a fix whose night task ended with a commit, pressed the same way as the item's other answers (the path comes from the daemon; chat's `suggestion_answer` presses it too). Pinned by `tests/test_next_leaps_21b_queue.py`. |
| POST | `/self-fixes/{fix_id}/throw-away` | KEEP | Next leaps 21-b: "Throw it away" on the same item (two presses on the page; chat's `suggestion_answer` after its card): the session's own discard, its branch kept. The path comes from the daemon. Pinned by `tests/test_next_leaps_21b_queue.py`. |
| DELETE | `/goals/{goal_id}` | KEEP (group D) | Deleting a goal from Chat: group D is giving it a button on the Autonomy page (by hand: `GET` of the path is called). |
| POST | `/iron-proxy/accounts/{account_id}/signout` | KEEP (group D) | Signing an Iron-Proxy account out: group D is reconnecting it on the Connections card. |
| GET | `/build/sessions/{thread_id}/ci` | KEEP (group D) | A coding session's pull-request watch: group D is showing it in the session's views. |
| DELETE | `/triggers/calendar/url` | KEEP (group D) | Removing a saved calendar link: group D is reconnecting it on the Reflex page. |
| GET | `/routing` | KEEP (unsure) | Auto routing's view (suggested model, tiers). Its only screen was the title-bar ModelSwitcher, removed in this wave; Auto is still set through Settings rows (`default_provider` "auto", `routing_model`) and from chat. The owner decides whether Auto needs its own press again or these three go. Checked in review: no screen calls any of the three; Auto stays choosable as the default (Settings › Models, whose Default provider list starts with "auto", and the chat's settings tools), but not for one chat (the composer's model menu has no Auto row). `/routing/enable`'s only extra over the Settings rows is picking the cheapest connected model as the classifier. |
| POST | `/routing/enable` | KEEP (unsure) | Turns Auto on with the cheapest connected model (as above). |
| POST | `/routing/disable` | KEEP (unsure) | Turns Auto off, back to a connected model (as above). |
| GET | `/fleet/code-route` | KEEP (unsure) | Coding work pointed at a local node. The Settings rows `fleet_code_target`/`fleet_code_route_enabled` are the current way; this route also checks the target is a routable node. Checked in review: the settings writer does NOT (it saves any `fleet_code_target` text), so this route is the only door that refuses a target that is not a routable fleet node. Removing it would lose that check. |
| PUT | `/fleet/code-route` | KEEP (unsure) | As above. |
| GET | `/fleet/nodes/{node_id}/history` | KEEP (unsure) | A node's telemetry series, written for sparklines the Fleet page never drew. |
| POST | `/fleet/probe` | KEEP (unsure) | What answers at an address before it is saved. Its only screen was the Model servers page's own add form, retired in v1.455.0 (readiness Wave H item 31: ONE add form, on Settings › Connections, which reads a server's models through `/connections/endpoints/models` instead). Saves nothing; kept for scripts and a later preview on the one form. |
| GET | `/build/library` | KEEP (unsure) | A folder's whole harness library; the session views read `GET /build/sessions/{id}/library`. |
| POST | `/build/sessions/{thread_id}/reflect` | KEEP (unsure) | Asks for the library reflection now; the screens wait for the idle stretch. |
| POST | `/agents/remote/{name}/run` | KEEP (unsure) | Runs a remote agent once with a task (headless); chat and agents reach remotes through `delegate_remote` and rooms. |
| GET | `/artifacts/{name}` | KEEP (unsure) | One agent artifact's metadata and text; the Artifacts page lists code artifacts, and the creative library serves files through `/creative/file/{name}`. |
| GET | `/fs/home` | KEEP (unsure) | The home folder's path; the directory tree starts from `/fs/drives` instead. |
| POST | `/code-artifacts` | KEEP (unsure) | Save a script by hand; the Artifacts page has no Save form (agents save through the code tool). By hand: the list's `GET` is called. |
| POST | `/workflows/runs/prune` | KEEP (unsure) | Trims finished workflow-run history (the newest `keep` stay); nothing calls it. By hand: `/workflows/runs/${id}` reads as a caller. |
| GET | `/skills/proposals` | KEEP (unsure) | The skill-proposal list; the Skills page reads proposals inside `GET /skills/learning`. By hand: `/skills/${name}` reads as a caller. |

## What this wave removed from the dashboard

The seven modules imported only by tests: `components/EventStream.tsx`,
`components/FirstRunWizard.tsx`, `components/ModelSwitcher.tsx`,
`components/overview/AppGrid.tsx`, `components/overview/HealthCard.tsx`,
`components/PowerTips.tsx` and `lib/tileDrag.ts`, plus the parts of
`lib/appTiles.ts` only AppGrid read (the tile catalogue, arrangement and
groups). `recordOpen` and `recordDoorOpen` stay: the nav and the chat's doors
call them.
