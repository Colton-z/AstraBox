import { Loader2, Search } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { ErrorNote } from '@/components/shell/ErrorNote';
import { useAutoLoadMore } from '@/hooks/useAutoLoadMore';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';
import { InputGroup, InputGroupAddon, InputGroupInput } from '@/components/ui/input-group';

/**
 * Under this many rows the eye finds a row faster than typing does, so search
 * would only announce "there is too much here" about a list where there isn't
 * (docs/frontend-design.md §5). Shared by every list page through the `total`
 * prop below, so no page re-decides the number.
 */
const SCANNABLE_ROWS = 12;

/**
 * Search field with a leading magnifier — the combo every list page repeats.
 *
 * The kit's `InputGroup` owns the pairing: the magnifier is a real addon inside
 * the field's border, so the field keeps one focus ring around both parts and
 * the glyph cannot drift out of the text as the control's height changes. An
 * icon absolutely positioned over a plain field would instead need its padding
 * kept in step with the icon's size by hand.
 */
export function ConsoleSearch({
  value,
  onChange,
  total,
  placeholder,
  className,
}: {
  value: string;
  onChange: (v: string) => void;
  /** How many rows exist unfiltered. Below a scannable count the field does not render. */
  total: number;
  placeholder?: string;
  className?: string;
}) {
  // A typed query keeps its field even if rows fall below the threshold —
  // hiding the control while it is still filtering would leave the list
  // invisibly narrowed with nothing on screen to clear.
  if (total <= SCANNABLE_ROWS && !value) return null;
  return (
    <InputGroup className={cn('w-full min-w-0 basis-full sm:flex-1 sm:basis-auto sm:max-w-xs', className)}>
      <InputGroupAddon>
        <Search />
      </InputGroupAddon>
      <InputGroupInput
        placeholder={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </InputGroup>
  );
}

/**
 * The recurring first-column treatment: a display name over a secondary line.
 * The secondary line is mono only when it is a machine identity — a slug the
 * reader will type, a session id they will paste. Prose (a description) stays
 * in the text face; mono on prose claims an identity it does not have
 * (docs/frontend-design.md §6).
 */
export function NameCell({
  name,
  sub,
  subKind = 'id',
  className,
}: {
  name: React.ReactNode;
  sub?: React.ReactNode;
  /** What the secondary line is: a machine identity (mono) or prose (text face). */
  subKind?: 'id' | 'text';
  className?: string;
}) {
  return (
    <div className={cn('min-w-0', className)}>
      <div className="truncate font-medium text-foreground">{name}</div>
      {sub != null && sub !== '' && (
        <div
          className={cn(
            'truncate text-11 text-muted-foreground',
            subKind === 'id' && 'console-val',
          )}
        >
          {sub}
        </div>
      )}
    </div>
  );
}

/** The toolbar row that holds search + filter chips above a console table. */
export function ConsoleToolbar({ children, className }: { children: React.ReactNode; className?: string }) {
  // empty:hidden — when every child hides itself (§5: zero rows, so search is
  // under its threshold and every chip count agrees), the band leaves no trace
  // above the empty state. A `display:none` element is not a flex item, so the
  // gap its page column would put beside it goes with it.
  return <div className={cn('flex w-full min-w-0 flex-wrap items-center gap-2 sm:gap-3 empty:hidden', className)}>{children}</div>;
}

/**
 * The foot of a list the server pages: it reads the next page into the list
 * as the reader scrolls to it, and shows the failure of that read in its place.
 *
 * Renders nothing once the list is whole. A failed page keeps the rows already
 * shown and stops reading further until the reader retries, so the failure is
 * the one read's, not the list's.
 */
export function ConsoleLoadMore({
  hasMore,
  loading,
  error,
  onLoadMore,
}: {
  hasMore: boolean;
  loading: boolean;
  error: string;
  onLoadMore: () => void;
}) {
  const { t } = useTranslation();
  const sentinel = useAutoLoadMore<HTMLDivElement>(hasMore && !loading && !error, onLoadMore);
  if (!hasMore && !error) return null;
  return (
    <div ref={sentinel} data-slot="console-load-more" className="flex min-h-9 flex-col items-center justify-center gap-2 px-3 py-2">
      {error ? (
        <>
          <ErrorNote>{error}</ErrorNote>
          {hasMore && (
            <Button variant="outline" size="sm" onClick={onLoadMore}>
              {t('common:retry')}
            </Button>
          )}
        </>
      ) : (
        loading && (
          <span role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            {t('common:loading')}
          </span>
        )
      )}
    </div>
  );
}
