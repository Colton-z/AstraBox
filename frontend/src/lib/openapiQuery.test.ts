import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';

import { $api } from './openapiQuery';

describe('$api (openapi-react-query)', () => {
  it('builds typed queryOptions backed by the OpenAPI paths schema', () => {
    const opts = $api.queryOptions('get', '/api/v1/admin-api/process/health');
    expect(opts.queryKey[0]).toBe('get');
    expect(opts.queryKey[1]).toBe('/api/v1/admin-api/process/health');
    expect(typeof opts.queryFn).toBe('function');

    const qc = new QueryClient();
    qc.setQueryData(opts.queryKey, { status: 'ok' } as never);
    expect(qc.getQueryData(opts.queryKey)).toEqual({ status: 'ok' });
  });
});
