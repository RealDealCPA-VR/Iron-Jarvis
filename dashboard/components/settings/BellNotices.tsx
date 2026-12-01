"use client";

/**
 * 17-a (build-out plan R1.8; "Every new notice: its cap and its off switch":
 * the night review's off switch is a Notifications row). The bell rows a kind
 * of notice can be stopped from, drawn on the Notifications card. It is the
 * Settings page's ONE control for each key below (SettingsHome
 * CONTROLLED_IN_SECTION), so Settings › Connections shows no second
 * "Notifications" heading beside the card; the schema row still serves chat
 * ("stop telling me about the night review"), Settings search and
 * `?focus=<key>`, which open this card. A press saves through THE writer
 * (`PUT /settings/values`), so the change has Undo in the ledger like one
 * made in chat.
 *
 * 17-b (R3.22, D-17.3): a second card, "On your phone", holds the night
 * review's phone message (`night_review_phone`): OFF until the owner turns
 * it on (not set reads off), the count only. The bell switch also stops the
 * line under the next chat reply (the same notice, read in either place).
 */
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Bell, Smartphone } from "lucide-react";
import { get, put } from "@/lib/api";
import { Card, ErrorNote } from "@/components/ui";

export interface BellSwitch {
  key: string;
  label: string;
  hint: string;
  /** What a value never set reads as (the setting's own default). */
  defaultOn: boolean;
  /** The card it is drawn on. */
  where: "bell" | "phone";
}

/** The schema rows' own words (`settings/schema.py`). */
export const BELL_SWITCHES: readonly BellSwitch[] = [
  {
    key: "night_review_notice",
    label: "Tell me in the bell what the night review found",
    hint:
      "One row in the bell the morning after the night review made suggestions, and one line under " +
      "your next chat reply until you read either. Off: they still wait in Improvements, and nothing " +
      "rings.",
    defaultOn: true,
    where: "bell",
  },
  {
    key: "night_review_phone",
    label: "Send the night review's count to my phone",
    hint:
      "One message the morning after the night review made suggestions, to each of your destinations " +
      "except This PC: how many there are, never what they say. Off until you turn it on.",
    defaultOn: false,
    where: "phone",
  },
];

export const BELL_CARD_TITLE = "In the bell";
/** 17-b: the card of the kinds that may reach the phone. */
export const PHONE_CARD_TITLE = "On your phone";
export const BELL_SAVE_FAILED = "Couldn't change the setting. Try again.";

/** Is `sw` on, given the saved values (a value never set reads as its default)? */
export function switchOn(sw: BellSwitch, values: Record<string, unknown>): boolean {
  const v = values[sw.key];
  return typeof v === "boolean" ? v : sw.defaultOn;
}

const CARDS: readonly { where: BellSwitch["where"]; title: string; icon: ReactNode; testId: string }[] = [
  { where: "bell", title: BELL_CARD_TITLE, icon: <Bell size={15} />, testId: "bell-notices" },
  { where: "phone", title: PHONE_CARD_TITLE, icon: <Smartphone size={15} />, testId: "phone-notices" },
];

export function BellNotices() {
  // null = not read yet, or unreadable: a switch whose state is unknown is
  // not drawn (it could show the wrong side).
  const [values, setValues] = useState<Record<string, unknown> | null>(null);
  const [busy, setBusy] = useState("");
  // The failed save's line, under the card whose switch it was.
  const [problem, setProblem] = useState<{ where: BellSwitch["where"]; text: string } | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await get<{ values?: Record<string, unknown> }>("/settings/values");
      setValues(r?.values ?? {});
    } catch {
      setValues(null);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function press(sw: BellSwitch, on: boolean) {
    setBusy(sw.key);
    setProblem(null);
    try {
      await put("/settings/values", { values: { [sw.key]: on } });
      setValues((v) => ({ ...(v ?? {}), [sw.key]: on }));
    } catch {
      setProblem({ where: sw.where, text: BELL_SAVE_FAILED });
    } finally {
      setBusy("");
    }
  }

  if (values === null) return null;
  return (
    <>
      {CARDS.map((card) => (
        <Card key={card.where} title={card.title} icon={card.icon}>
          <ul className="space-y-3" data-testid={card.testId}>
            {BELL_SWITCHES.filter((sw) => sw.where === card.where).map((sw) => {
              const on = switchOn(sw, values);
              return (
                <li key={sw.key} className="flex items-start gap-3">
                  <button
                    type="button"
                    role="switch"
                    aria-checked={on}
                    aria-label={sw.label}
                    data-testid={`bell-switch-${sw.key}`}
                    disabled={busy === sw.key}
                    onClick={() => void press(sw, !on)}
                    className={`relative mt-0.5 h-[18px] w-8 shrink-0 rounded-full border transition-colors disabled:opacity-60 ${
                      on ? "border-accent/40 bg-accent/30" : "border-white/10 bg-white/[0.05]"
                    }`}
                  >
                    <span
                      className={`absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full transition-all ${
                        on ? "left-[0.95rem] bg-accent" : "left-[3px] bg-zinc-400"
                      }`}
                    />
                  </button>
                  <span className="min-w-0">
                    <span className="block text-[13px] text-zinc-200">{sw.label}</span>
                    <span className="block text-[12px] leading-relaxed text-zinc-500">{sw.hint}</span>
                  </span>
                </li>
              );
            })}
          </ul>
          {problem?.where === card.where && (
            <div className="mt-3">
              <ErrorNote>{problem.text}</ErrorNote>
            </div>
          )}
        </Card>
      ))}
    </>
  );
}
