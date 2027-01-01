import React, { useState, useRef, useCallback, useEffect, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import Ansi from 'ansi-to-react';
import { followTerminalCommand, interruptTerminal, runTerminalCommandStream } from '../api';
import type { TerminalEvent } from '../api';
import {
  Terminal,
  TerminalActions,
  TerminalContent,
  TerminalCopyButton,
  TerminalHeader,
} from '@/components/ai-elements/terminal';
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from '@/components/ui/input-group';
import { Button } from '@/components/ui/button';

interface TerminalLine {
  type: 'cmd' | 'stdout' | 'stderr' | 'exit' | 'info';
  text: string;
}

const lineClasses: Record<TerminalLine['type'], string> = {
  stdout: 'text-foreground',
  stderr: 'text-destructive',
  cmd: 'text-primary',
  exit: 'text-muted-foreground italic',
  info: 'text-muted-foreground italic',
};

/** The pause before reading a command's record again after its stream dropped. */
const REFOLLOW_DELAY_MS = 500;

function normalizeCwd(value?: string | null): string {
  const cwd = String(value ?? '').trim();
  return cwd.startsWith('/') ? cwd : '';
}

export default function TerminalPanel({
  sessionId,
  enabled,
  initialCwd,
  onCwdChange,
  canActivate = false,
  activating = false,
  onActivate,
  onSandboxGone,
}: {
  sessionId: string;
  enabled: boolean;
  initialCwd?: string | null;
  onCwdChange?: (cwd: string) => void;
  canActivate?: boolean;
  activating?: boolean;
  onActivate?: () => void;
  onSandboxGone?: () => void;
}) {
  const { t } = useTranslation();
  const [lines, setLines] = useState<TerminalLine[]>([]);
  const [input, setInput] = useState('');
  const [cwd, setCwd] = useState(() => normalizeCwd(initialCwd));
  const [status, setStatus] = useState<'ready' | 'running' | 'stopping' | 'error'>('ready');
  const activeControllerRef = useRef<AbortController | null>(null);
  const cwdRef = useRef(cwd);
  /**
   * The command on screen: its id once acknowledged, where its output starts
   * in `lines`, the last recorded event read back, and whether it has ended.
   */
  const commandRef = useRef<{ id: string | null; outputStart: number; lastSeq: number | null; ended: boolean } | null>(null);

  const replaceCurrentCwd = useCallback((value?: string | null) => {
    const next = normalizeCwd(value);
    cwdRef.current = next;
    setCwd(next);
    if (next) onCwdChange?.(next);
  }, [onCwdChange]);

  const setCurrentCwd = useCallback((value?: string | null) => {
    const next = normalizeCwd(value);
    if (!next) return;
    replaceCurrentCwd(next);
  }, [replaceCurrentCwd]);

  const handleTerminalEvent = useCallback((event: TerminalEvent) => {
    const command = commandRef.current;
    if (command && typeof event.seq === 'number') command.lastSeq = event.seq;
    if (event.type === 'ack') {
      if (command && !command.id) command.id = event.command_id ?? null;
      setCurrentCwd(event.working_directory);
    } else if (event.type === 'cwd') {
      setCurrentCwd(event.path);
    } else if (event.type === 'stdout') {
      setLines((prev) => [...prev, { type: 'stdout', text: event.text ?? '' }]);
    } else if (event.type === 'stderr') {
      setLines((prev) => [...prev, { type: 'stderr', text: event.text ?? '' }]);
    } else if (event.type === 'exit') {
      if (command) command.ended = true;
      setLines((prev) => [...prev, { type: 'exit', text: t('misc:terminal.exit_code', { code: event.exit_code ?? '?' }) }]);
    }
  }, [setCurrentCwd, t]);

  /**
   * Read a command again after its stream dropped, from its record. Events
   * read back carry their `seq`; until one has been, the command is read from
   * its first event and the output shown for it so far is replaced.
   */
  const followAgain = useCallback(async (signal: AbortSignal) => {
    const command = commandRef.current;
    if (!command?.id || command.ended) return;
    await new Promise((resolve) => window.setTimeout(resolve, REFOLLOW_DELAY_MS));
    if (signal.aborted) return;
    if (command.lastSeq === null) {
      const outputStart = command.outputStart;
      setLines((prev) => prev.slice(0, outputStart));
    }
    await followTerminalCommand(
      sessionId,
      { commandId: command.id, afterSeq: command.lastSeq ?? -1 },
      handleTerminalEvent,
      signal,
    );
  }, [handleTerminalEvent, sessionId]);

  const runCommand = useCallback(
    async (command: string) => {
      const cmd = command.trim();
      if (!cmd) return;
      if (!enabled) return;
      if (status === 'running' || status === 'stopping') return;

      setLines((prev) => {
        commandRef.current = { id: null, outputStart: prev.length + 1, lastSeq: null, ended: false };
        return [...prev, { type: 'cmd', text: `$ ${cmd}` }];
      });
      setStatus('running');

      const controller = new AbortController();
      activeControllerRef.current?.abort();
      activeControllerRef.current = controller;

      let failed = false;
      try {
        await runTerminalCommandStream(
          sessionId,
          cmd,
          handleTerminalEvent,
          controller.signal,
          cwdRef.current || undefined,
        );
      } catch (err) {
        const e = err as Error & { name?: string; code?: string };
        if (e?.name !== 'AbortError' && !commandRef.current?.id) {
          failed = true;
          setLines((prev) => [...prev, { type: 'info', text: e.message }]);
          if (e?.code === 'SANDBOX_GONE') {
            onSandboxGone?.();
          }
        }
      }
      // A stream that ended before the command did lost its connection: the
      // command runs on, and its record has the rest.
      try {
        while (!controller.signal.aborted && commandRef.current?.id && !commandRef.current.ended) {
          await followAgain(controller.signal);
        }
      } catch (err) {
        const e = err as Error & { name?: string; code?: string };
        if (e?.name !== 'AbortError') {
          failed = true;
          setLines((prev) => [...prev, { type: 'info', text: e.message }]);
          if (e?.code === 'SANDBOX_GONE') {
            onSandboxGone?.();
          }
        }
      } finally {
        if (activeControllerRef.current === controller) {
          activeControllerRef.current = null;
        }
        setStatus(failed ? 'error' : 'ready');
      }
    },
    [enabled, followAgain, handleTerminalEvent, onSandboxGone, sessionId, status]
  );

  const stopCommand = useCallback(async () => {
    if (status !== 'running') return;
    setStatus('stopping');
    try {
      // The terminal's own interrupt answers once the command has ended; its
      // stream delivers the last output and the exit.
      const result = await interruptTerminal(sessionId);
      if (result.status === 'completed') {
        setLines((prev) => [...prev, { type: 'info', text: t('misc:terminal.interrupted') }]);
      }
    } catch (err) {
      setLines((prev) => [...prev, { type: 'info', text: (err as Error).message }]);
      setStatus((current) => (current === 'stopping' ? 'running' : current));
    }
  }, [sessionId, status, t]);

  useEffect(() => {
    replaceCurrentCwd(initialCwd);
  }, [initialCwd, replaceCurrentCwd]);

  const handleEventRef = useRef(handleTerminalEvent);
  handleEventRef.current = handleTerminalEvent;
  const followAgainRef = useRef(followAgain);
  followAgainRef.current = followAgain;

  useEffect(() => {
    activeControllerRef.current?.abort();
    activeControllerRef.current = null;
    if (!enabled) return;

    // A command started before this panel opened — on another tab, or before
    // a reload — is still the terminal's; follow it to its end.
    const controller = new AbortController();
    activeControllerRef.current = controller;
    void (async () => {
      let running = false;
      try {
        running = await followTerminalCommand(sessionId, { afterSeq: -1 }, (event) => {
          if (event.type === 'ack' && !running) {
            running = true;
            setStatus('running');
            setLines((prev) => {
              commandRef.current = { id: event.command_id ?? null, outputStart: prev.length + 1, lastSeq: null, ended: false };
              return [...prev, { type: 'cmd', text: `$ ${event.command ?? ''}` }];
            });
          }
          handleEventRef.current(event);
        }, controller.signal);
        while (running && !controller.signal.aborted && commandRef.current?.id && !commandRef.current.ended) {
          await followAgainRef.current(controller.signal);
        }
      } catch (err) {
        const e = err as Error & { name?: string };
        if (e?.name !== 'AbortError') setLines((prev) => [...prev, { type: 'info', text: e.message }]);
      } finally {
        if (activeControllerRef.current === controller) {
          activeControllerRef.current = null;
          if (running) setStatus('ready');
        }
      }
    })();

    return () => {
      controller.abort();
      if (activeControllerRef.current === controller) activeControllerRef.current = null;
    };
  }, [enabled, sessionId]);

  // What the copy button hands over, and what `TerminalContent` watches to
  // keep the view pinned to the newest line. The session as a reader sees it:
  // the command lines included, so a copied transcript still says what
  // produced each block of output.
  const transcript = useMemo(() => lines.map((line) => line.text).join('\n'), [lines]);

  const sendCommand = async () => {
    if (!enabled) return;
    const cmd = input.trim();
    if (!cmd) return;
    setInput('');
    await runCommand(cmd);
  };

  const statusColorClass = !enabled
    ? 'text-muted-foreground'
    : status === 'ready'
      ? 'text-mint-fg'
      : status === 'running'
        ? 'text-teal-fg'
        : status === 'stopping'
          ? 'text-destructive'
          : 'text-muted-foreground';

  const statusLabel = !enabled
    ? t('misc:terminal.status_session_not_ready')
    : status === 'ready'
      ? t('misc:terminal.status_idle')
      : status === 'running'
        ? t('misc:terminal.status_running')
        : status === 'stopping'
          ? t('misc:terminal.status_stopping')
          : t('misc:terminal.status_error');

  const showStatus = !enabled || status !== 'ready';

  /*
    `Terminal` supplies the frame, copy action and newest-output scrolling.
    `TerminalPanel` passes the joined transcript as `output` so copying and
    scroll tracking include command lines, while custom children preserve the
    distinction between commands, stdout and stderr.

    The composition also overrides the vendored terminal's fixed neutral
    palette with the console's theme tokens; `TerminalPanel.test.tsx` checks
    that property on the rendered elements. The icon-only copy action receives
    its accessible name here (docs/frontend-design.md §10).

    `TerminalStatus` renders only while `isStreaming`, but this panel must also
    name the state in which the session cannot run commands.
  */
  return (
    <Terminal
      output={transcript}
      isStreaming={status === 'running'}
      className="h-full min-w-0 max-w-full border-border bg-muted font-mono text-13 leading-relaxed text-foreground"
    >
      <TerminalHeader className="shrink-0 flex-wrap items-start gap-2 border-border px-3 py-2 sm:flex-nowrap sm:gap-3 sm:px-4">
        <div className="min-w-0 flex-1">
          {/* The same header the files panel wears, and the same rule: a path
              or nothing. Why there is no path belongs to the body below, which
              already says it; repeating it here would state it twice, a size
              larger (docs/frontend-design.md §1). */}
          <div className="text-11 text-muted-foreground">{t('misc:terminal.current_dir')}</div>
          <div className="break-all font-mono text-11 leading-4 text-muted-foreground">
            {cwd || '—'}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {!enabled && lines.length > 0 && (canActivate || activating) && onActivate ? (
            <Button
              data-testid="terminal-activate-session"
              size="sm"
              variant="outline"
              onClick={onActivate}
              disabled={activating}
            >
              {activating ? t('misc:terminal.activating') : t('misc:terminal.activate')}
            </Button>
          ) : null}
          {showStatus ? (
            <span className={`text-xs font-medium ${statusColorClass}`}>
              {statusLabel}
            </span>
          ) : null}
          <TerminalActions>
            <TerminalCopyButton
              aria-label={t('misc:terminal.copy_output')}
              className="size-9 text-muted-foreground hover:bg-accent hover:text-foreground sm:size-7"
              disabled={lines.length === 0}
            />
          </TerminalActions>
        </div>
      </TerminalHeader>
      <TerminalContent className="max-h-none min-h-0 flex-1 text-13">
        {lines.length === 0 ? (
          !enabled && (canActivate || activating) && onActivate ? (
            <div className="flex flex-col items-start gap-2">
              <span className="text-muted-foreground text-sm">
                {activating ? t('misc:terminal.activating_hint') : t('misc:terminal.activate_hint')}
              </span>
              <Button
                data-testid="terminal-activate-session"
                size="sm"
                variant="outline"
                onClick={onActivate}
                disabled={activating}
              >
                {activating ? t('misc:terminal.activating') : t('misc:terminal.activate')}
              </Button>
            </div>
          ) : (
            <span className="text-muted-foreground text-sm">
              {enabled ? t('misc:terminal.ready_hint') : t('misc:terminal.not_ready_hint')}
            </span>
          )
        ) : (
          lines.map((line, i) => (
            <div key={i} className={`whitespace-pre-wrap break-all ${lineClasses[line.type]}`}>
              {/* A command's output arrives as the process wrote it. Rendering
                  it through the same reader upstream's default body uses keeps
                  an escape sequence from landing in the panel as literal text
                  on the day a tool decides it is talking to a terminal. */}
              <Ansi>{line.text}</Ansi>
            </div>
          ))
        )}
      </TerminalContent>
      <div className="shrink-0 border-t border-border bg-background p-2">
        {/* `InputGroup` owns the focus-within ring for the prompt and its
            adjacent actions, giving the compound control one focus affordance
            as required by §11. */}
        <InputGroup className="min-w-0">
          <InputGroupAddon>
            <span className="font-mono font-bold text-primary select-none">$</span>
          </InputGroupAddon>
          <InputGroupInput
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={t('misc:terminal.input_placeholder')}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                void sendCommand();
              }
            }}
            disabled={!enabled || status === 'running' || status === 'stopping'}
            className="min-w-0 font-mono text-base sm:text-13"
          />
          <InputGroupAddon align="inline-end">
            <InputGroupButton
              variant="secondary"
              className="min-h-8 sm:min-h-0"
              onClick={() => void stopCommand()}
              disabled={!enabled || status !== 'running'}
            >
              {status === 'stopping' ? t('misc:terminal.stopping') : t('misc:terminal.stop')}
            </InputGroupButton>
          </InputGroupAddon>
        </InputGroup>
      </div>
    </Terminal>
  );
}
