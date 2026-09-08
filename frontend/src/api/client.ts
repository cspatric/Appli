/**
 * The typed client for this application's API.
 *
 * Every request and response type in this file comes from `schema.d.ts`, which
 * is generated from the server's own `/openapi.json` — which is in turn
 * generated from the Pydantic models that validate the requests. So the types
 * the frontend compiles against and the rules the backend enforces are the same
 * declaration, two generations removed. Renaming a field on the server breaks
 * `npm run build` here, instead of breaking a page at runtime.
 *
 * Regenerate with `npm run types` while the API is running.
 */
import type { components } from './schema';

type Schemas = components['schemas'];

export type GenerationRequest = Schemas['GenerationRequest'];
export type GenerationAccepted = Schemas['GenerationAccepted'];
export type ResumeState = Schemas['ResumeState'];
export type ResumeDetail = Schemas['ResumeDetail'];
export type ResumeList = Schemas['ResumeList'];
export type ResumeSummary = Schemas['ResumeSummary'];
export type ResumeContent = Schemas['ResumeContentModel'];
export type FidelityFinding = Schemas['FidelityFindingModel'];
export type ProfileOverview = Schemas['ProfileOverview'];
export type ProfileEntry = Schemas['ProfileEntry'];
export type ProfileProject = Schemas['ProfileProject'];
/**
 * The body of a section save.
 *
 * `Partial`, because a request carries exactly one of these fields — the one
 * belonging to the section being saved. The generated type marks them all
 * present: openapi-typescript treats a field with a `default` as always there,
 * which is true of a response and not of a request.
 */
export type ProfileSectionUpdate = Partial<Schemas['ProfileSectionUpdate']>;
export type SkillFamily = Schemas['SkillFamily'];
export type SavedSection = Schemas['SavedSection'];
export type Plan = Schemas['PlanModel'];
export type PlanList = Schemas['PlanList'];
export type CreditBalance = Schemas['CreditBalance'];
export type CreditEntry = Schemas['CreditEntryModel'];
export type PurchaseResult = Schemas['PurchaseResult'];
export type CheckoutRequest = Schemas['CheckoutRequest'];
export type CheckoutResponse = Schemas['CheckoutResponse'];
export type CheckoutStatus = Schemas['CheckoutStatus'];

/** The sections of the profile that can be edited, in the order the page shows them. */
export const EDITABLE_SECTIONS = [
  'header',
  'skills',
  'experience',
  'education',
  'courses',
  'certificates',
  'projects',
] as const;

export type EditableSection = (typeof EDITABLE_SECTIONS)[number];
export type SessionResponse = Schemas['SessionResponse'];
export type AuthProviderList = Schemas['AuthProviderList'];

/** A failure the API described, with the status that came with it. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }

  /** Not signed in. The caller shows the gate rather than an error. */
  get isUnauthenticated(): boolean {
    return this.status === 401;
  }
}

/**
 * The CSRF token, from the cookie first and the meta tag second.
 *
 * The cookie is rewritten on every response, so it follows a session that was
 * renewed; a value captured once at boot ages with the tab. Reading it per
 * request is what keeps a page left open overnight from being rejected for
 * presenting a token that is no longer the session's.
 */
function csrfToken(): string {
  const fromCookie = document.cookie
    .split('; ')
    .find((entry) => entry.startsWith('XSRF-TOKEN='))
    ?.split('=')[1];

  return fromCookie ? decodeURIComponent(fromCookie) : '';
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...options,
    // The session is a cookie. Without this, every request is anonymous and the
    // API answers 401 to a browser that is, in fact, signed in.
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRF-Token': csrfToken(),
      ...options.headers,
    },
  });

  if (!response.ok) {
    // Every failure on this API is an ErrorResponse. A body that is not JSON
    // means something upstream of the application answered — a proxy, a crash —
    // and the status is the only honest thing left to report.
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, body?.error ?? `Request failed (${response.status}).`);
  }

  return response.json() as Promise<T>;
}

export const api = {
  session: () => request<SessionResponse>('/auth/session'),
  providers: () => request<AuthProviderList>('/auth/providers'),
  signOut: () => request<SessionResponse>('/auth/logout', { method: 'POST' }),

  profile: (language = 'en') => request<ProfileOverview>(`/api/profile?language=${language}`),

  /** Replaces a section whole: records with an id are kept, the rest created or dropped. */
  saveProfileSection: (section: EditableSection, body: ProfileSectionUpdate, language = 'en') =>
    request<SavedSection>(`/api/profile/${section}?language=${language}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  plans: () => request<PlanList>('/api/plans'),
  credits: () => request<CreditBalance>('/api/credits'),
  /** Opens a payment. Pix answers with a QR code; a card answers with a URL. */
  checkout: (body: Partial<CheckoutRequest>) =>
    request<CheckoutResponse>('/api/checkout', { method: 'POST', body: JSON.stringify(body) }),

  checkoutStatus: (purchaseId: number) =>
    request<CheckoutStatus>(`/api/checkout/${purchaseId}`),

  buy: (plan: string) =>
    request<PurchaseResult>('/api/credits/purchase', {
      method: 'POST',
      body: JSON.stringify({ plan }),
    }),

  history: (limit = 20) => request<ResumeList>(`/api/resumes?limit=${limit}`),
  resume: (id: number) => request<ResumeDetail>(`/api/resumes/${id}`),
  state: (id: number) => request<ResumeState>(`/api/resumes/${id}/state`),

  generate: (payload: GenerationRequest) =>
    request<GenerationAccepted>('/api/resumes', { method: 'POST', body: JSON.stringify(payload) }),

  /** Not fetched: the browser downloads it, and the cookie goes with the navigation. */
  pdfUrl: (id: number) => `/api/resumes/${id}.pdf`,
};
