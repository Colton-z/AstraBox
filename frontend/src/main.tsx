import React from 'react';
import ReactDOM from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { RouterProvider } from '@tanstack/react-router';

import './i18n';
import './styles.css';

import { queryClient } from '@/lib/queryClient';
import { createAppRouter } from '@/router/createAppRouter';
import { startFrontendReleaseGuard } from './frontendRelease';

startFrontendReleaseGuard();

const router = createAppRouter();

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </React.StrictMode>,
);
