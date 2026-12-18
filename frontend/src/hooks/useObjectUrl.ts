import { useLayoutEffect, useState } from 'react';

/**
 * A URL the page can show `blob` by, for as long as the component that asks
 * is mounted; `undefined` for no blob.
 *
 * The URL is made in a layout effect rather than during render so that the
 * effect that revokes it is the one that made it: React may run a render and
 * its effects twice, and a URL made in render would be revoked by the first
 * cleanup while the second render still showed it. The state update lands
 * before the browser paints, so the picture does not flash empty.
 */
export function useObjectUrl(blob: Blob | null | undefined): string | undefined {
  const [url, setUrl] = useState<string>();
  useLayoutEffect(() => {
    if (!blob) {
      setUrl(undefined);
      return;
    }
    const next = URL.createObjectURL(blob);
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [blob]);
  return url;
}
