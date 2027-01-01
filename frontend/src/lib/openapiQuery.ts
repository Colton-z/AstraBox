import createClient from 'openapi-react-query';

import { apiFetchClient } from '@/api';

/**
 * Strongly-typed TanStack Query client built on the shared `openapi-fetch`
 * transport (`apiFetchClient`) and generated OpenAPI `paths` schema.
 */
export const $api = createClient(apiFetchClient);
