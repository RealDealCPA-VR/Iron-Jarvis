# What changed in Iron Jarvis

*One paragraph per version, made from the Handbook's own sections. Settings › System › Updates shows the paragraph for the version you are on; the Handbook holds the full story of each change.*

## v1.636.0

**A local model's long job no longer stops mid-file.** If you run a model on your own PC or network, long coding jobs could end in the middle: the model would read your files, say "Now I'll write the answer", and stop, with nothing written.

## v1.635.0

**Add what you copied, your screen, or a file to Quick Ask.** Under the Quick Ask box (**Ctrl+Shift+Space**) there are now three buttons: **What I copied**, **My screen** and **Add a file**.

## v1.634.0

**Your own model can do this skill.** If you have a model running on this PC or on your own network (Ollama, LM Studio or a similar model server), the night review now does one more thing for a new skill that did the job all three times: it **tries the skill three times on your own model too**, on the same throwaway copy of your files.

## v1.633.0

**Change one part of a document, beside the chat.** A Word document or a markdown file that a chat made or was given now opens beside the chat on the **canvas**: the document as a page you can select in.

## v1.632.0

**Edits that land.** When a model changes a file, it has to say exactly which text to replace.

## v1.631.0

**A new skill that fell short is fixed and tried again.** When the night review tries a new skill on a copy of your files and it falls short, the night review now **fixes the one step where the try went differently from your own work**, then tries the skill three more times.

## v1.630.0

**A model server that only reuses a repeated request.** Some model servers of your own keep just the last request they were sent, and can only reuse it when the next request repeats it whole and adds to the end.

## v1.629.0

**Big tasks start inside the chat.** Ask for something long, made of several pieces of work ("research the three competitors, compare their prices, draft a one-page summary, then make a checklist"), and Jarvis still answers.

## v1.628.0

**New skills are tried before you see them.** When you ask for the same kind of task on three different days, the night review writes a skill for it and leaves it in **Improvements**.

## v1.627.0

**Change what you selected in Word, in place.** Select a paragraph in a document that is open in Word, say "half as long and friendlier" in Chat, and Jarvis changes it right there in Word.

## v1.626.0

**Chat beside any page.** A small chat can now sit on the right of any page, and it knows the page you are on.

## v1.624.0

**A coding reply that says "now I'll do it" and stops is sent back.** Sometimes a model, most often a small one, reads your files, writes "All files read.

## v1.623.0

**Label an issue on GitHub, find it in Tonight.** You can now hand a GitHub issue to the night shift by labelling it.

## v1.622.0

**Review comments answered one commit each, then one press to push and reply.** When people comment on a pull request a coding session (Chat › Code) opened, **Answer these** now leaves your branch tidy: each comment you ticked is answered on its own, and each answer is a small commit of its own.

## v1.621.0

**A local model no longer starts its own cloud review.** With **Hand work to my team first** on, a model is told which kinds of work to hand to your team, reviews among them.

## v1.620.0

**Problems in chats and coding sessions can be sent too.** **Send to the Iron Jarvis team** cards on Improvements now also come from problems in your chats and coding sessions, not only from agent runs.

## v1.619.0

**Told when a problem you sent is fixed.** When you sent a problem to the Iron Jarvis team (with **Send to the Iron Jarvis team** on Improvements) and a later version fixes it, the first time you open **Improvements** after updating you see one line:

## v1.618.0

**A cloud reviewer checks a local model's work in one short call.** When a model on your own PC or network does a coding job and your reviewer is a model in the cloud, the review of the finished change is now one short call instead of a long run with tools.

## v1.616.0

**A search result opens the chat at the message it found.** When a search finds words said far back in a long chat, opening the result now takes you to that message, with the messages around it, instead of to the bottom of the chat.

## v1.615.0

**Send a problem to the Iron Jarvis team.** When something keeps going wrong inside Iron Jarvis, **Improvements** now offers a card: *Something is broken inside “read document”*, with how often it happened.
