/**
 * 10-c (R4.35): "Send its files to my phone", the one switch a schedule
 * (`payload.send_files`) and a rule (`send_files`) share. Off unless ticked:
 * after a run finishes, the files it made go through the daemon's one door
 * (`comm/media.send_to_phone`), which holds the caps and the folder rule.
 */
export const SEND_FILES_LABEL = "Send its files to my phone";

/** 10-c review: the help says a destination that takes files is needed (with
 *  none, the row says the files were not sent, and why). */
export const SEND_FILES_HELP =
  "After a run finishes, the files it made go to your phone through Telegram, Slack or email: at most five, 20 MB each, only from the folder it worked in. Local only work asks on the phone first.";

/** The words a row adds when the switch is on (a rule's row and a schedule's). */
export const SENDS_FILES_WORDS = "Its files go to your phone.";

/** 10-c review 3: why the box is off on a schedule set to "Don't notify" (the
 *  daemon refuses the two together: scheduling/knobs.SEND_FILES_SILENT). */
export const SEND_FILES_SILENT_WORDS = "A schedule set to “Don't notify” sends no files to your phone.";
