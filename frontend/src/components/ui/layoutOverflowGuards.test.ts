import { describe, expect, it } from 'vitest';

const SOURCE_FILES = import.meta.glob<string>(
  ['/src/**/*.ts', '/src/**/*.tsx', '!/src/**/*.test.ts', '!/src/**/*.test.tsx'],
  { query: '?raw', import: 'default', eager: true },
);

const DISPLAY_CONFLICTS = new Set(['flex', 'inline-flex', 'grid', 'inline-grid']);

function splitVariant(token: string): [string, string] {
  const idx = token.lastIndexOf(':');
  return idx === -1 ? ['', token] : [token.slice(0, idx), token.slice(idx + 1)];
}

function extractBalancedBlock(text: string, openBraceIndex: number): string {
  let depth = 0;
  let quote: string | null = null;
  for (let i = openBraceIndex; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === '\\') {
        i++;
      } else if (ch === quote) {
        quote = null;
      }
      continue;
    }
    if (ch === "'" || ch === '"' || ch === '`') {
      quote = ch;
    } else if (ch === '{') {
      depth++;
    } else if (ch === '}') {
      depth--;
      if (depth === 0) {
        return text.slice(openBraceIndex + 1, i);
      }
    }
  }
  return '';
}

function extractClassLiterals(text: string): Array<{ line: number; value: string }> {
  const results: Array<{ line: number; value: string }> = [];

  const attrRegex = /\bclassName\s*=\s*(?:"([^"]*)"|'([^']*)'|\{)/g;
  for (const match of text.matchAll(attrRegex)) {
    const startIdx = match.index ?? 0;
    const line = text.slice(0, startIdx).split('\n').length;
    if (match[1] !== undefined || match[2] !== undefined) {
      results.push({ line, value: match[1] ?? match[2] ?? '' });
    } else {
      const expr = extractBalancedBlock(text, startIdx + match[0].length - 1);
      for (const strMatch of expr.matchAll(/(["'`])((?:\\.|(?!\1)[^\\])*)\1/g)) {
        results.push({ line, value: strMatch[2] });
      }
    }
  }

  const cvaRegex = /\bcva\s*\(\s*(["'])((?:\\.|(?!\1)[^\\])*)\1/g;
  for (const match of text.matchAll(cvaRegex)) {
    const line = text.slice(0, match.index ?? 0).split('\n').length;
    results.push({ line, value: match[2] });
  }

  return results;
}

function findLineClampDisplayCollisions(text: string): string[] {
  const violations: string[] = [];
  for (const { line, value } of extractClassLiterals(text)) {
    if (!value.includes('line-clamp-')) continue;
    const byPrefix = new Map<string, Set<string>>();
    for (const token of value.split(/\s+/).filter(Boolean)) {
      const [prefix, utility] = splitVariant(token);
      let group = byPrefix.get(prefix);
      if (!group) {
        group = new Set<string>();
        byPrefix.set(prefix, group);
      }
      group.add(utility);
    }
    for (const [prefix, utilities] of byPrefix) {
      const hasLineClamp = [...utilities].some((u) => u.startsWith('line-clamp-'));
      const hasDisplay = [...utilities].some((u) => DISPLAY_CONFLICTS.has(u));
      if (hasLineClamp && hasDisplay) {
        violations.push(`line ${line} (prefix="${prefix}"): ${value}`);
      }
    }
  }
  return violations;
}

function findTruncateNegativeMarginMaxWidthCollisions(text: string): string[] {
  const violations: string[] = [];
  for (const { line, value } of extractClassLiterals(text)) {
    const byPrefix = new Map<string, Set<string>>();
    for (const token of value.split(/\s+/).filter(Boolean)) {
      const [prefix, utility] = splitVariant(token);
      let group = byPrefix.get(prefix);
      if (!group) {
        group = new Set<string>();
        byPrefix.set(prefix, group);
      }
      group.add(utility);
    }
    for (const [prefix, utilities] of byPrefix) {
      const hasTruncate = utilities.has('truncate');
      const hasMaxFull = utilities.has('max-w-full');
      const hasNegMx = [...utilities].some((u) => u.startsWith('-mx-'));
      const hasPx = [...utilities].some((u) => u.startsWith('px-'));
      if (hasTruncate && hasMaxFull && hasNegMx && hasPx) {
        violations.push(`line ${line} (prefix="${prefix}"): ${value}`);
      }
    }
  }
  return violations;
}

describe('layout overflow guards', () => {
  it('never mixes line-clamp-* with flex/grid display utilities on the same element', () => {
    const fileEntries = Object.entries(SOURCE_FILES);
    expect(fileEntries.length).toBeGreaterThan(50);

    const failures: string[] = [];
    for (const [filePath, source] of fileEntries) {
      const hits = findLineClampDisplayCollisions(source);
      for (const hit of hits) {
        failures.push(`${filePath}:${hit}`);
      }
    }
    expect(failures).toEqual([]);
  });

  it('keeps shrink/min-width guards on shared layout and item primitives', async () => {
    const read = (rel: string) => {
      const text = SOURCE_FILES[`/src/${rel}`];
      expect(text, `missing /src/${rel}`).toBeTruthy();
      return text;
    };

    // The two display clashes upstream ships are the only edits inside the
    // vendored files; scripts/checks/upstream.py declares both as ALLOWED_DRIFT.
    expect(read('components/ui/item.tsx')).toMatch(/function ItemTitle[\s\S]*?flex w-fit max-w-full min-w-0 items-center/);
    expect(read('components/ui/select.tsx')).toMatch(/function SelectValue[\s\S]*?min-w-0 flex-1 truncate text-left/);

    // Everything else is a property no vendored class sets, keyed by data-slot.
    const nodeFs = 'node:fs';
    const fs = await import(/* @vite-ignore */ nodeFs) as {
      readFileSync: (path: URL, encoding: string) => string;
    };
    const stylesCss = fs.readFileSync(new URL('../../styles.css', import.meta.url), 'utf8');
    const ruleFor = (selector: string) => {
      const at = stylesCss.indexOf(selector);
      expect(at, `no styles.css rule names ${selector}`).toBeGreaterThan(-1);
      return stylesCss.slice(at, stylesCss.indexOf('}', at));
    };
    for (const slot of ['field-content', 'item-content', 'item-header', 'item-footer', 'sidebar-inset', 'tabs-content', 'tabs-panel']) {
      expect(ruleFor(`[data-slot="${slot}"]`)).toMatch(/min-width:\s*0;/);
    }
    expect(ruleFor('[data-slot="menu-content"]')).toMatch(/width:\s*auto;[\s\S]*min-width:\s*var\(--anchor-width\);/);
    expect(ruleFor('[data-slot="tabs-list"][data-variant="line"] :is([data-slot="tabs-trigger"], [data-slot="tabs-tab"]):focus-visible')).toMatch(/--tw-ring-inset:\s*inset;/);
    expect(ruleFor(':is([data-slot="tabs-content"], [data-slot="tabs-panel"]):focus-visible')).toMatch(/outline:\s*2px solid var\(--ring\);/);
    expect(ruleFor(':is([data-slot="sidebar-menu-button"], [data-sidebar="menu-button"]):focus-visible')).toMatch(/--tw-ring-inset:\s*inset;/);
    expect(ruleFor('textarea:is([data-slot="textarea"], [data-slot="input-group-control"])')).toMatch(/min-width:\s*0;/);
    expect(ruleFor('[data-slot="item-description"]')).toMatch(/min-width:\s*0;[\s\S]*overflow-wrap:\s*break-word;/);
    expect(ruleFor('[data-slot="item-actions"]')).toMatch(/flex-shrink:\s*0;/);
    for (const slot of ['dialog-content', 'alert-dialog-content']) {
      expect(ruleFor(`[data-slot="${slot}"]`)).toMatch(/max-height:\s*90dvh;[\s\S]*overflow-y:\s*auto;/);
    }

    // The file tree's rows are drawn by the panel, which passes the guards in.
    const filesPanel = read('session/components/SessionFilesPanel.tsx');
    expect(filesPanel.match(/<FileTreeName className="min-w-0">/g)).toHaveLength(2);
    expect(filesPanel.match(/<FileTreeActions className="shrink-0">/g)).toHaveLength(2);
    expect(filesPanel).toMatch(/<FileTreeFile\s+className="w-full min-w-0 max-w-full"/);
  });

  it('keeps interaction cards height-bounded with non-shaved scroll focus rings', () => {
    const read = (rel: string) => {
      const text = SOURCE_FILES[`/src/${rel}`];
      expect(text, `missing /src/${rel}`).toBeTruthy();
      return text;
    };

    const footerSrc = read('session/components/SessionPendingInteractionFooter.tsx');
    expect(footerSrc).toMatch(/<ReadingColumn[^>]*>\s*<PendingInteractionCard/);
    expect(footerSrc).toContain('className="flex shrink-0 items-center justify-end gap-2"');

    const interactionCards = [
      {
        path: 'components/composer/QuestionnaireInteractionCard.tsx',
        scrollPattern: /data-slot="pending-interaction-scroll-body"[^>]*overflow-y-auto[^>]*py-1/,
      },
      {
        path: 'components/composer/DecisionInteractionCard.tsx',
        scrollPattern: /<CardContent[^>]*overflow-y-auto[^>]*py-1/,
      },
      {
        path: 'components/composer/PlanConfirmationInteractionCard.tsx',
        scrollPattern: /<CardContent[^>]*overflow-y-auto[^>]*py-1/,
      },
      {
        path: 'components/composer/ToolPermissionInteractionCard.tsx',
        scrollPattern: /<CardContent[^>]*overflow-y-auto[^>]*py-1/,
      },
    ];

    for (const { path: cardPath, scrollPattern } of interactionCards) {
      const src = read(cardPath);
      expect(src, `${cardPath} Card`).toContain('className="flex min-h-0 max-h-full flex-col overflow-hidden"');
      expect(src, `${cardPath} CardHeader`).toContain('<CardHeader className="shrink-0">');
      expect(src, `${cardPath} CardFooter`).toMatch(/<CardFooter className="shrink-0\b/);
      expect(src, `${cardPath} scroll body`).toMatch(scrollPattern);
    }
  });

  it('never mixes truncate, px-*, -mx-*, and max-w-full on the same element', () => {
    const failures: string[] = [];
    for (const [filePath, source] of Object.entries(SOURCE_FILES)) {
      for (const hit of findTruncateNegativeMarginMaxWidthCollisions(source)) {
        failures.push(`${filePath}:${hit}`);
      }
    }
    expect(failures).toEqual([]);

    const primitivesSrc = SOURCE_FILES['/src/session/components/ConversationPrimitives.tsx'];
    expect(primitivesSrc).toMatch(/data-slot="inline-editable-title"[\s\S]*?-mx-1[\s\S]*?<button[\s\S]*?max-w-full truncate[\s\S]*?px-1/);

    const headerSrc = SOURCE_FILES['/src/session/components/SessionHeader.tsx'];
    expect(headerSrc).toContain('<InlineEditableTitle');
    expect(headerSrc).toMatch(/<span data-testid="session-agent" className="[^"]*\binline-block\b[^"]*max-w-32 truncate[^"]*sm:max-w-48/);
    expect(headerSrc).toMatch(/<Link[\s\S]*?data-testid="session-agent"[\s\S]*?className="[^"]*\binline-block\b[^"]*max-w-32 truncate[^"]*sm:max-w-48/);
  });

  it('bounds .markdown containers, tables, inline code, and drawer scrollers via product primitives', async () => {
    const partsSrc = SOURCE_FILES['/src/session/components/MessageParts.tsx'];
    const listSrc = SOURCE_FILES['/src/session/components/MessageList.tsx'];
    const composerSrc = SOURCE_FILES['/src/session/components/SessionComposerBox.tsx'];
    const primitivesSrc = SOURCE_FILES['/src/session/components/ConversationPrimitives.tsx'];
    const drawerSrc = SOURCE_FILES['/src/session/components/SubagentTranscriptDrawer.tsx'];

    expect(partsSrc).not.toContain('@/components/ai-elements/message');
    expect(listSrc).not.toContain('@/components/ai-elements/message');
    expect(composerSrc).not.toContain('@/components/ai-elements/queue');

    expect(primitivesSrc).toMatch(/data-slot="markdown-prose"[\s\S]*?className=\{cn\('markdown min-w-0 max-w-full'/);
    expect(primitivesSrc).toMatch(/data-slot="markdown-table-scroll" className="my-2 max-w-full overflow-x-auto"/);
    expect(primitivesSrc).toMatch(/data-slot="attachment-strip"[\s\S]*?flex w-full self-stretch flex-wrap items-center justify-start/);
    expect(drawerSrc).toContain('className="min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden"');

    const nodeFs = 'node:fs';
    const fs = await import(/* @vite-ignore */ nodeFs) as {
      readFileSync: (path: URL, encoding: string) => string;
    };
    const stylesCss = fs.readFileSync(new URL('../../styles.css', import.meta.url), 'utf8');
    expect(stylesCss).toMatch(/\.markdown\s*\{[^}]*min-width:\s*0;[^}]*max-width:\s*100%;[^}]*overflow-wrap:\s*anywhere;/s);
    expect(stylesCss).toMatch(/\.markdown pre\s*\{[^}]*max-width:\s*100%;[^}]*overflow-x:\s*auto;/s);
    expect(stylesCss).toMatch(/\.markdown :not\(pre\) > code\s*\{[^}]*overflow-wrap:\s*anywhere;/s);
  });

  it('keeps DialogContent and SettingsDialog content pane horizontally bounded', () => {
    const dialogSrc = SOURCE_FILES['/src/components/ui/dialog.tsx'];
    const settingsSrc = SOURCE_FILES['/src/settings/SettingsDialog.tsx'];
    const cardSrc = SOURCE_FILES['/src/components/ui/card.tsx'];

    expect(dialogSrc).toContain('overflow-x-hidden');
    expect(dialogSrc).toContain('[&>*]:min-w-0');
    expect(settingsSrc).toMatch(/data-testid="settings-content-pane"[\s\S]*?overflow-x-hidden/);
    expect(cardSrc).toMatch(/data-slot="card-content"[\s\S]*?min-w-0/);
  });
});
