import React, { forwardRef, useCallback, useMemo } from 'react';
import {
  Link as TanStackLink,
  Outlet as TanStackOutlet,
  useLocation as useTanStackLocation,
  useNavigate as useTanStackNavigate,
  useRouter,
  useRouterState,
} from '@tanstack/react-router';

export type ToObject = {
  pathname?: string;
  search?: string;
  hash?: string;
};

export type To = string | ToObject;

export type NavigateOptions = {
  replace?: boolean;
  state?: unknown;
  preventScrollReset?: boolean;
};

function normalizePathname(raw: string): string {
  if (!raw) return '/';
  return raw.startsWith('/') ? raw : `/${raw}`;
}

function resolvePathAgainst(basePathname: string, targetPath: string): string {
  if (targetPath.startsWith('/')) return targetPath;
  const baseDir = basePathname.endsWith('/')
    ? basePathname
    : basePathname.slice(0, basePathname.lastIndexOf('/') + 1) || '/';
  try {
    return new URL(targetPath, `http://local${baseDir}`).pathname;
  } catch {
    return normalizePathname(targetPath);
  }
}

export function parsePlainSearch(searchStr: string): Record<string, string> {
  const clean = searchStr.startsWith('?') ? searchStr.slice(1) : searchStr;
  const out: Record<string, string> = {};
  if (!clean) return out;
  const params = new URLSearchParams(clean);
  for (const [k, v] of params.entries()) {
    out[k] = v;
  }
  return out;
}

export function stringifyPlainSearch(searchObj: Record<string, unknown>): string {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(searchObj || {})) {
    if (v === undefined || v === null || v === '') continue;
    params.set(k, String(v));
  }
  const encoded = params.toString();
  return encoded ? `?${encoded}` : '';
}

function splitTo(to: To, currentPathname: string): {
  pathname: string;
  search: Record<string, string>;
  hash?: string;
} {
  if (typeof to === 'string') {
    const hashIdx = to.indexOf('#');
    const withoutHash = hashIdx >= 0 ? to.slice(0, hashIdx) : to;
    const hash = hashIdx >= 0 ? to.slice(hashIdx + 1) : undefined;
    const qIdx = withoutHash.indexOf('?');
    const rawPath = qIdx >= 0 ? withoutHash.slice(0, qIdx) : withoutHash;
    const rawSearch = qIdx >= 0 ? withoutHash.slice(qIdx) : '';
    const pathname = rawPath ? resolvePathAgainst(currentPathname, rawPath) : currentPathname;
    return {
      pathname,
      search: parsePlainSearch(rawSearch),
      hash: hash || undefined,
    };
  }
  const pathname = to.pathname
    ? resolvePathAgainst(currentPathname, to.pathname)
    : currentPathname;
  return {
    pathname,
    search: parsePlainSearch(to.search ?? ''),
    hash: to.hash ? to.hash.replace(/^#/, '') : undefined,
  };
}

function matchPathPattern(pattern: string, pathname: string): { params: Record<string, string>; pathname: string } | null {
  const patParts = pattern.replace(/\/+$/, '').split('/').filter(Boolean);
  const pathParts = pathname.replace(/\/+$/, '').split('/').filter(Boolean);
  const params: Record<string, string> = {};
  for (let i = 0; i < patParts.length; i++) {
    const p = patParts[i];
    if (p === '*') {
      params['*'] = pathParts.slice(i).join('/');
      return { params, pathname };
    }
    if (i >= pathParts.length) return null;
    if (p.startsWith(':')) {
      try {
        params[p.slice(1)] = decodeURIComponent(pathParts[i]);
      } catch {
        params[p.slice(1)] = pathParts[i];
      }
      continue;
    }
    if (p !== pathParts[i]) return null;
  }
  if (pathParts.length !== patParts.length) return null;
  return { params, pathname };
}

export function useLocation(): {
  pathname: string;
  search: string;
  hash: string;
  state: unknown;
  key: string;
} {
  const loc = useTanStackLocation();
  return useMemo(() => {
    const searchStr = typeof loc.searchStr === 'string'
      ? (loc.searchStr ? (loc.searchStr.startsWith('?') ? loc.searchStr : `?${loc.searchStr}`) : '')
      : stringifyPlainSearch((loc.search ?? {}) as Record<string, unknown>);
    const hashStr = loc.hash ? (loc.hash.startsWith('#') ? loc.hash : `#${loc.hash}`) : '';
    return {
      pathname: loc.pathname || '/',
      search: searchStr,
      hash: hashStr,
      state: loc.state ?? null,
      key: `${loc.pathname}${searchStr}${hashStr}`,
    };
  }, [loc.pathname, loc.searchStr, loc.search, loc.hash, loc.state]);
}

export function useNavigate() {
  const tsNavigate = useTanStackNavigate();
  const router = useRouter();
  return useCallback(
    (to: To | number, options?: NavigateOptions) => {
      if (typeof to === 'number') {
        if (to < 0) router.history.back();
        else if (to > 0) router.history.forward();
        return;
      }
      const currentPath = router.state.location.pathname || '/';
      const resolved = splitTo(to, currentPath);
      void tsNavigate({
        to: resolved.pathname as never,
        search: resolved.search as never,
        hash: resolved.hash,
        state: options?.state as never,
        replace: options?.replace,
        resetScroll: options?.preventScrollReset ? false : undefined,
      });
    },
    [router, tsNavigate],
  );
}

export function useParams<T extends Record<string, string | undefined> = Record<string, string | undefined>>(): T {
  const matches = useRouterState({ select: (s) => s.matches });
  return useMemo(() => {
    const merged: Record<string, string | undefined> = {};
    for (const m of matches) {
      const p = m.params as Record<string, string | undefined> | undefined;
      if (p) Object.assign(merged, p);
    }
    return merged as T;
  }, [matches]);
}

export function matchPath(pattern: string | { path: string; end?: boolean }, pathname: string) {
  const rawPath = typeof pattern === 'string' ? pattern : pattern.path;
  return matchPathPattern(rawPath, pathname);
}

export function useMatch(pattern: string | { path: string; end?: boolean }) {
  const { pathname } = useLocation();
  return useMemo(() => matchPath(pattern, pathname), [pattern, pathname]);
}

export function useInRouterContext(): boolean {
  try {
    return Boolean(useRouter({ warn: false }));
  } catch {
    return false;
  }
}

export type SetURLSearchParams = (
  nextInit:
    | URLSearchParams
    | string
    | Record<string, string | string[]>
    | ((prev: URLSearchParams) => URLSearchParams),
  navigateOpts?: { replace?: boolean },
) => void;

export function useSearchParams(): [URLSearchParams, SetURLSearchParams] {
  const { pathname, search, hash } = useLocation();
  const tsNavigate = useTanStackNavigate();
  const currentParams = useMemo(() => new URLSearchParams(search), [search]);

  const setParams = useCallback<SetURLSearchParams>(
    (nextInit, navigateOpts) => {
      const next = typeof nextInit === 'function'
        ? nextInit(new URLSearchParams(search))
        : nextInit instanceof URLSearchParams
          ? nextInit
          : new URLSearchParams(nextInit as string | Record<string, string>);
      const searchObj: Record<string, string> = {};
      for (const [k, v] of next.entries()) {
        searchObj[k] = v;
      }
      void tsNavigate({
        to: pathname as never,
        search: searchObj as never,
        hash: hash ? hash.slice(1) : undefined,
        replace: navigateOpts?.replace,
      });
    },
    [hash, pathname, search, tsNavigate],
  );

  return [currentParams, setParams];
}

export type LinkProps = Omit<React.AnchorHTMLAttributes<HTMLAnchorElement>, 'href'> & {
  to: To;
  replace?: boolean;
  state?: unknown;
  preload?: 'intent' | 'viewport' | 'render' | false;
};

export const Link = forwardRef<HTMLAnchorElement, LinkProps>(function Link(
  { to, replace, state: _state, preload = 'intent', ...rest },
  ref,
) {
  const { pathname: currentPath } = useLocation();
  const resolved = splitTo(to, currentPath);
  return (
    <TanStackLink
      ref={ref}
      to={resolved.pathname as never}
      search={resolved.search as never}
      hash={resolved.hash}
      replace={replace}
      preload={preload}
      {...(rest as Record<string, unknown>)}
    />
  );
});

export type NavLinkProps = Omit<LinkProps, 'className'> & {
  end?: boolean;
  className?: string | ((props: { isActive: boolean }) => string | undefined);
};

export const NavLink = forwardRef<HTMLAnchorElement, NavLinkProps>(function NavLink(
  { to, end = false, className, ...rest },
  ref,
) {
  const { pathname: currentPath } = useLocation();
  const resolved = splitTo(to, currentPath);
  const targetPath = resolved.pathname.replace(/\/+$/, '') || '/';
  const normCurrent = currentPath.replace(/\/+$/, '') || '/';
  const isActive = end
    ? normCurrent === targetPath
    : normCurrent === targetPath || (targetPath !== '/' && normCurrent.startsWith(`${targetPath}/`));
  const cls = typeof className === 'function' ? className({ isActive }) : className;
  return <Link ref={ref} to={to} className={cls} aria-current={isActive ? 'page' : undefined} {...rest} />;
});

export function Navigate({ to, replace = false, state }: { to: To; replace?: boolean; state?: unknown }) {
  const navigate = useNavigate();
  const key = typeof to === 'string' ? to : `${to.pathname ?? ''}${to.search ?? ''}${to.hash ?? ''}`;
  const toRef = React.useRef(to);
  toRef.current = to;
  const firedKeyRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (firedKeyRef.current === key) return;
    firedKeyRef.current = key;
    navigate(toRef.current, { replace, state });
  }, [navigate, replace, key, state]);
  return null;
}

export const Outlet = TanStackOutlet;
