import { api } from './api.js'

// Disabled observers still share and update the authentication query's options.
export const localAccountQueryFn = ({ signal }) => api('/auth/me', { signal })
