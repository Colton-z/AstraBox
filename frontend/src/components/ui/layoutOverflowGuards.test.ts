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

  it('keeps shrink/min-width guards on shared layout and item primitives', () => {
    const read = (rel: string) => {
      const text = SOURCE_FILES[`/src/${rel}`];
      expect(text, `missing /src/${rel}`).toBeTruthy();
      return text;
    };

    const itemSrc = read('components/ui/item.tsx');
    expect(itemSrc).toMatch(/function ItemContent[\s\S]*?flex min-w-0 flex-1 flex-col/);
    expect(itemSrc).toMatch(/function ItemTitle[\s\S]*?flex w-fit max-w-full min-w-0 items-center/);
    expect(itemSrc).toMatch(/function ItemActions[\s\S]*?flex shrink-0 items-center/);
    expect(itemSrc).toMatch(/function ItemHeader[\s\S]*?flex min-w-0 basis-full items-center/);
    expect(itemSrc).toMatch(/function ItemFooter[\s\S]*?flex min-w-0 basis-full items-center/);

    const fileTreeSrc = read('components/ai-elements/file-tree.tsx');
    expect(fileTreeSrc).toMatch(/FileTreeName[\s\S]*?min-w-0 truncate/);
    expect(fileTreeSrc).toMatch(/FileTreeFolder[\s\S]*?flex w-full min-w-0 items-center/);
    expect(fileTreeSrc).toMatch(/FileTreeFile[\s\S]*?flex min-w-0 cursor-pointer items-center/);
    expect(fileTreeSrc).toMatch(/FileTreeActions[\s\S]*?ml-auto flex shrink-0 items-center/);

    expect(read('components/ui/tabs.tsx')).toMatch(/TabsContent[\s\S]*?min-w-0 flex-1/);
    expect(read('components/ui/field.tsx')).toMatch(/FieldContent[\s\S]*?flex min-w-0 flex-1 flex-col/);
    expect(read('components/ui/sidebar.tsx')).toMatch(/SidebarInset[\s\S]*?relative flex min-w-0 w-full flex-1 flex-col/);
    expect(read('components/ui/textarea.tsx')).toMatch(/function Textarea[\s\S]*?min-w-0/);
    expect(read('components/ui/dialog.tsx')).toMatch(/function DialogContent[\s\S]*?max-h-\[90dvh\]/);
    expect(read('components/ui/alert-dialog.tsx')).toMatch(/function AlertDialogContent[\s\S]*?max-h-\[90dvh\]/);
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
});
