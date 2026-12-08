/**
 * 10-c (R4.35): "Send its files to my phone", the one switch a schedule
 * (`payload.send_files`) and a rule (`send_files`) share. Off unless ticked:
 * after a run finishes, the files it made go through the daemon's one door
 * (`comm/media.send_to_phone`), which holds the caps and the folder rule.
 */
export const SEND_FILES_LABEL = "Send its files to my phone";

export const SEND_FILES_HELP =
  "After a run finishes, the files it made go to your phone: at most five, 20 MB each, only from the folder it worked in. Local only work asks on the phone first.";

/** The words a row adds when the switch is on. */
export const SENDS_FILES_WORDS = "Its files go to your phone.";
