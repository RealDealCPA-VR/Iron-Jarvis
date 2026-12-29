"use client";

/**
 * The "In front" line above the message box: what is open in Excel
 * (v1.468.0, lib/excelNow.ts), in Word (idea 32-a, lib/officeNow.ts) and in
 * PowerPoint (idea 32-c, lib/officeNow.ts). Quiet, one line, and nothing at
 * all while none of them runs or shows a file.
 *
 * It owns its reads and its ONE switch ("Use it in this chat", for all three;
 * the window opened beside one program turns it on by itself for THAT program
 * only, and the others wait for the user's own press there), and writes them
 * into the stores; the chat page only reads those stores when a message goes
 * out, so this line never re-renders the page.
 *
 * Reads at Excel's pace: when the app starts, when the window gains focus and
 * on a press, never on a timer. While Word or PowerPoint runs, ONE helper
 * answers for Excel, Word and PowerPoint (GET /office/live/now); while only
 * Excel runs, Excel's own read is asked, exactly as before (GET /excel/live/now).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { FileText, PanelRightOpen, Presentation, RefreshCw, Sheet } from "lucide-react";
import { get } from "@/lib/api";
import { useDaemon } from "@/lib/daemon";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import {
  BESIDE_NAMES,
  besideAppOfShell,
  decodeExcelNow,
  EXCEL_BESIDE_TITLE,
  EXCEL_NOW_MIN_GAP_MS,
  EXCEL_OFF_LINE,
  EXCEL_ON_LEAD,
  EXCEL_REFRESH_LABEL,
  EXCEL_STOP_LABEL,
  EXCEL_USE_LABEL,
  EXCEL_USE_TITLE,
  excelNowWords,
  excelShellBridge,
  excelUseBesideApp,
  excelUseByUser,
  excelUseChosen,
  excelUseOn,
  IN_FRONT_BESIDE_LABEL,
  noteExcelNow,
  setExcelUse,
  type BesideApp,
  type ExcelNow,
} from "@/lib/excelNow";
import {
  decodeSlidesNow,
  decodeWordNow,
  IN_FRONT_USE_TITLE,
  noteSlidesNow,
  noteWordNow,
  SLIDES_OFF_LINE,
  SLIDES_ON_LEAD,
  slidesNowWords,
  WORD_OFF_LINE,
  WORD_ON_LEAD,
  wordNowWords,
  type SlidesNow,
  type WordNow,
} from "@/lib/officeNow";

type Health = { excel_open?: boolean; word_open?: boolean; powerpoint_open?: boolean } | null | undefined;

export function InFrontStrip() {
  const health = useDaemon().health as Health;
  const excelRunning = health?.excel_open === true;
  const wordRunning = health?.word_open === true;
  const slidesRunning = health?.powerpoint_open === true;
  const [now, setNow] = useState<ExcelNow | null>(null);
  const [word, setWord] = useState<WordNow | null>(null);
  const [deck, setDeck] = useState<SlidesNow | null>(null);
  const [on, setOn] = useState(false);
  // On by the user's own press (not only as the window beside one program):
  // every program's name goes out only then.
  const [byUser, setByUser] = useState(false);
  // The program the switch is on for by itself (this window was opened
  // beside it), or "".
  const [besideFor, setBesideFor] = useState<BesideApp | "">("");
  const [beside, setBeside] = useState(false);
  const [canBeside, setCanBeside] = useState(false);
  const inFlight = useRef(false);
  const lastAt = useRef(0);
  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const epoch = useDaemonEpoch();
  const prevEpochRef = useRef(epoch);
  const running = useRef({ excel: excelRunning, word: wordRunning, slides: slidesRunning });
  running.current = { excel: excelRunning, word: wordRunning, slides: slidesRunning };

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      inFlight.current = false;
    };
  }, []);

  const take = useCallback((xl: ExcelNow, wd: WordNow, dk: SlidesNow) => {
    noteExcelNow(xl);
    setNow(xl);
    noteWordNow(wd);
    setWord(wd);
    noteSlidesNow(dk);
    setDeck(dk);
  }, []);

  const read = useCallback(async (force: boolean) => {
    if (inFlight.current) return;
    if (!force && Date.now() - lastAt.current < EXCEL_NOW_MIN_GAP_MS) return;
    inFlight.current = true;
    lastAt.current = Date.now();
    const seq = ++seqRef.current;
    const { excel, word: wordOn, slides } = running.current;
    try {
      if (wordOn || slides) {
        // One helper answers all three apps (names only).
        const raw = (await get("/office/live/now")) as Record<string, unknown> | null;
        if (!mountedRef.current || seq !== seqRef.current) return;
        const live = running.current;
        take(
          live.excel ? decodeExcelNow(raw?.excel) : decodeExcelNow(null),
          live.word ? decodeWordNow(raw?.word) : decodeWordNow(null),
          live.slides ? decodeSlidesNow(raw?.powerpoint) : decodeSlidesNow(null),
        );
      } else {
        const raw = await get("/excel/live/now");
        if (!mountedRef.current || seq !== seqRef.current) return;
        const live = running.current;
        take(live.excel ? decodeExcelNow(raw) : decodeExcelNow(null), decodeWordNow(null), decodeSlidesNow(null));
      }
    } catch {
      if (!mountedRef.current || seq !== seqRef.current) return;
      take(decodeExcelNow(null), decodeWordNow(null), decodeSlidesNow(null));
    } finally {
      if (seq === seqRef.current) inFlight.current = false;
    }
  }, [take]);

  // The switch and the shell's "this is the window beside a program" fact.
  useEffect(() => {
    setOn(excelUseOn());
    setByUser(excelUseByUser());
    setBesideFor(excelUseBesideApp());
    const shell = excelShellBridge();
    setCanBeside(shell !== null);
    if (!shell) return;
    const besideNow = (b: boolean, said?: string) => {
      setBeside(b);
      const app = b ? besideAppOfShell(shell, said) : "";
      const was = excelUseBesideApp();
      if (b && app && (!excelUseChosen() || (was !== "" && was !== app))) {
        // The window opened to sit beside one program is for that program:
        // on from the start. Only while this window never chose (or it was
        // on by itself for another program, and is now moved beside this
        // one): the app says "beside" again after every page load, and this
        // line is drawn anew whenever the user comes back to the chat, so a
        // Stop the user pressed must hold or the file's names go out again
        // without a press. For THAT program ONLY: the others wait for the
        // user's own press.
        setExcelUse(true, "beside", app);
        setOn(true);
        setByUser(false);
        setBesideFor(app);
      }
    };
    besideNow(shell.beside() === true);
    return shell.onBeside(besideNow);
  }, []);

  // A program started or stopped (/health): invalidate any in-flight read so a
  // closed document is never written back to the global stores, then read or clear.
  useEffect(() => {
    seqRef.current += 1;
    inFlight.current = false;
    if (!excelRunning) {
      noteExcelNow(decodeExcelNow(null));
      setNow(decodeExcelNow(null));
    }
    if (!wordRunning) {
      noteWordNow(decodeWordNow(null));
      setWord(decodeWordNow(null));
    }
    if (!slidesRunning) {
      noteSlidesNow(decodeSlidesNow(null));
      setDeck(decodeSlidesNow(null));
    }
    if (excelRunning || wordRunning || slidesRunning) {
      void read(true);
    }
  }, [excelRunning, wordRunning, slidesRunning, read]);

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (epoch > 0 && (running.current.excel || running.current.word || running.current.slides)) {
      inFlight.current = false;
      void read(true);
    }
  }, [epoch, read]);

  // The user came back from a program to this window: the selection has moved.
  useEffect(() => {
    if (!excelRunning && !wordRunning && !slidesRunning) return;
    const again = () => {
      if (document.visibilityState === "visible") void read(false);
    };
    window.addEventListener("focus", again);
    document.addEventListener("visibilitychange", again);
    return () => {
      window.removeEventListener("focus", again);
      document.removeEventListener("visibilitychange", again);
    };
  }, [excelRunning, wordRunning, slidesRunning, read]);

  const excelShown = excelRunning && !!now?.open;
  const wordShown = wordRunning && !!word?.open;
  const slidesShown = slidesRunning && !!deck?.open;
  if (!excelShown && !wordShown && !slidesShown) return null;
  const onFor = (app: BesideApp) => on && (byUser || besideFor === app);
  const excelOn = onFor("excel");
  const wordOn = onFor("word");
  const slidesOn = onFor("powerpoint");
  const shown: BesideApp[] = [
    ...(excelShown ? (["excel"] as const) : []),
    ...(wordShown ? (["word"] as const) : []),
    ...(slidesShown ? (["powerpoint"] as const) : []),
  ];
  const besideApp: BesideApp | "" = shown.length === 1 ? shown[0] : "";
  const someOff = (excelShown && !excelOn) || (wordShown && !wordOn) || (slidesShown && !slidesOn);

  const turn = (next: boolean) => {
    setExcelUse(next);
    setOn(next);
    setByUser(next);
    setBesideFor("");
    if (next) void read(true);
  };

  const useButton = (
    <button
      type="button"
      data-testid="excel-now-use"
      title={wordShown || slidesShown ? IN_FRONT_USE_TITLE : EXCEL_USE_TITLE}
      onClick={() => turn(true)}
      className="rounded-full px-2 py-0.5 text-[12px] font-medium text-tone-success hover:bg-white/[0.05]"
    >
      {EXCEL_USE_LABEL}
    </button>
  );

  return (
    <div
      data-testid="in-front-strip"
      data-on={on ? "true" : "false"}
      data-word-on={wordOn ? "true" : "false"}
      data-slides-on={slidesOn ? "true" : "false"}
      className="flex w-full min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pt-2 text-[12px] text-zinc-400"
    >
      {excelShown && now && (
        <span data-testid="in-front-excel" className="inline-flex min-w-0 max-w-full items-center gap-1.5">
          <Sheet size={12} className={excelOn ? "shrink-0 text-tone-success" : "shrink-0 text-zinc-500"} aria-hidden />
          {excelOn ? (
            <span className="min-w-0 truncate">
              {EXCEL_ON_LEAD}: <span className="font-medium text-zinc-200">{excelNowWords(now)}</span>
            </span>
          ) : (
            <span className="min-w-0 truncate">
              {EXCEL_OFF_LINE}: <span className="text-zinc-300">{now.workbook}</span>
            </span>
          )}
        </span>
      )}
      {wordShown && word && (
        <span data-testid="in-front-word" className="inline-flex min-w-0 max-w-full items-center gap-1.5">
          <FileText size={12} className={wordOn ? "shrink-0 text-tone-success" : "shrink-0 text-zinc-500"} aria-hidden />
          {wordOn ? (
            <span className="min-w-0 truncate">
              {WORD_ON_LEAD}: <span className="font-medium text-zinc-200">{wordNowWords(word)}</span>
            </span>
          ) : (
            <span className="min-w-0 truncate">
              {WORD_OFF_LINE}: <span className="text-zinc-300">{word.document}</span>
            </span>
          )}
        </span>
      )}
      {slidesShown && deck && (
        <span data-testid="in-front-powerpoint" className="inline-flex min-w-0 max-w-full items-center gap-1.5">
          <Presentation size={12} className={slidesOn ? "shrink-0 text-tone-success" : "shrink-0 text-zinc-500"} aria-hidden />
          {slidesOn ? (
            <span className="min-w-0 truncate">
              {SLIDES_ON_LEAD}: <span className="font-medium text-zinc-200">{slidesNowWords(deck)}</span>
            </span>
          ) : (
            <span className="min-w-0 truncate">
              {SLIDES_OFF_LINE}: <span className="text-zinc-300">{deck.presentation}</span>
            </span>
          )}
        </span>
      )}
      {on ? (
        <>
          <button
            type="button"
            data-testid="excel-now-refresh"
            aria-label={EXCEL_REFRESH_LABEL}
            title={EXCEL_REFRESH_LABEL}
            onClick={() => void read(true)}
            className="rounded-full p-1 text-zinc-500 hover:bg-white/[0.05] hover:text-zinc-200"
          >
            <RefreshCw size={11} aria-hidden />
          </button>
          <button
            type="button"
            data-testid="excel-now-stop"
            onClick={() => turn(false)}
            className="rounded-full px-2 py-0.5 text-[12px] text-zinc-400 hover:bg-white/[0.05] hover:text-zinc-200"
          >
            {EXCEL_STOP_LABEL}
          </button>
          {someOff && useButton}
        </>
      ) : (
        useButton
      )}
      {canBeside && !beside && (
        <button
          type="button"
          data-testid="excel-now-beside"
          data-beside-app={besideApp}
          title={EXCEL_BESIDE_TITLE}
          onClick={() => void Promise.resolve(excelShellBridge()?.openBeside(besideApp)).catch(() => {})}
          className="ml-auto inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[12px] text-zinc-400 hover:bg-white/[0.05] hover:text-zinc-200"
        >
          <PanelRightOpen size={11} aria-hidden />
          {besideApp ? `${IN_FRONT_BESIDE_LABEL} ${BESIDE_NAMES[besideApp]}` : IN_FRONT_BESIDE_LABEL}
        </button>
      )}
    </div>
  );
}
