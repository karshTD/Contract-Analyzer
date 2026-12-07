// ---------------------------------------------------------------------------
// lib/api.ts
// Single source of truth for talking to the Flask backend.
// This file was missing from the repo — every page imported from it, so the
// app could not build and auth never persisted. Rebuilt here.
//
// Auth model (local email + password for now; swap to Google later without
// touching any page — only the functions in this file change):
//   1. register()/login() POST to Flask, which returns a JWT `token`.
//   2. We save that token in localStorage (for the Authorization header)
//      AND in a cookie called `auth_token` (so middleware.ts can gate routes).
//   3. On reload the token is still there → you stay signed in.
//   4. logout() clears both.
// ---------------------------------------------------------------------------

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://localhost:5000";

const TOKEN_KEY = "auth_token";

// ---------------------------------------------------------------------------
// Types (shapes the UI components expect)
// ---------------------------------------------------------------------------

export interface AuthUser {
  id: string;
  name: string;
  email: string;
}

export interface FlaggedClause {
  clause: string;
  score: number;
  matched_complaint: string;
}

export interface RiskReportData {
  overall_risk_level: "HIGH" | "MEDIUM" | "LOW" | "UNKNOWN";
  summary?: string;
  top_dangerous_clauses?: {
    title: string;
    description: string;
    impact: string;
    severity: "HIGH" | "MEDIUM" | "LOW";
  }[];
  financial_stress_assessment?: {
    high_stress_percentage: number;
    high_stress_avg_emi: number;
    low_stress_avg_emi: number;
    personal_stress_level: string;
    personal_stress_probability: number;
    emi_to_income_ratio: number;
    interpretation: string;
  };
  recommendations?: string[];
  sections_to_negotiate?: { clause: string; action: string }[];
  borrower_rights?: string[];
  // ── Multi-RAG (added so the Groq report visibly shows 4-domain evidence) ──
  multi_rag_insights?: {
    audited_clauses?: number;
    predatory_market_matches?: number;
    max_clause_severity?: number;
    penal_stacking_flag?: number;
    combined_stress_level?: string;
    combined_stress_probability?: number;
    dti_ratio?: number;
    theoretical_emi?: number;
    market_note?: string;
    borrower_note?: string;
  };
  legal_grounds?: string[];
  negotiation_brief?: string[];
}

export interface MultiRagClauseHit {
  doc_id?: string;
  rrf_score?: number;
  metadata?: Record<string, unknown>;
  text?: string;
}

export interface MultiRagClause {
  text?: string;
  clause_text?: string;
  signals?: { flags?: string[]; numbers?: Record<string, unknown> };
  hits?: Record<string, MultiRagClauseHit[]>;
}

export interface MultiRagAudit {
  clauses?: MultiRagClause[];
  total_clauses?: number;
  contract_risk_features?: {
    predatory_clause_count?: number;
    max_clause_severity?: number;
    penal_stacking_flag?: number;
  };
}

export interface MultiRagStress {
  combined_stress_level?: string;
  combined_stress_probability?: number;
  deterministic_math?: {
    theoretical_emi?: number;
    emi_gap_vs_theory?: number;
    dti_ratio?: number;
    total_payable?: number;
    total_interest?: number;
    deterministic_score?: number;
    deterministic_level?: string;
  };
  rf_model?: {
    rf_available?: boolean;
    stress_level?: string;
    stress_probability?: number;
  };
  risk_flag?: boolean;
}

export interface RedressalBrief {
  negotiation_points?: { signal?: string; point?: string; action?: string }[];
  disclosure_gaps?: string[];
  market_deviation_note?: string;
  escalation_path?: string[];
  borrower_note?: string;
  citations_note?: string;
}

export interface TaskStatus {
  status: "pending" | "processing" | "complete" | "failed";
  stage: number;
  stage_name: string;
  flagged_clauses: FlaggedClause[];
  risk_report: string;
  risk_report_structured?: RiskReportData;
  risk_level: "HIGH" | "MEDIUM" | "LOW" | null;
  message?: string;
  // Present on successful (/status → complete) responses from Flask.
  total_chunks?: number;
  total_elements?: number;
  loan_stats?: LoanStats | null;
  stress_analysis?: StressAnalysisItem[];
  filename?: string;
  // Additive Multi-RAG keys passed through by Flask /status.
  multi_rag_audit?: MultiRagAudit | null;
  multi_rag_stress?: MultiRagStress | null;
  redressal_brief?: RedressalBrief | null;
}

// One entry of the `stress_analysis` array returned with a complete task:
// [{ clause, stress_level, stress_probability, risk_flag }]
export interface StressAnalysisItem {
  clause: string;
  stress_level: string;
  stress_probability: number;
  risk_flag: boolean;
}

// Loan stats are best-effort; every field is optional so the dashboard can
// render whatever the backend happens to return.
//
// NOTE: Flask's /loan_stats proxies the MCP server, which returns
// snake_case stress fields (high_stress_count, avg_emi_high_stress,
// high_stress_rate, ...). The *_risk_count / average_amount aliases are kept
// for backwards compatibility but are NOT sent by the current backend.
export interface LoanStats {
  total_loans?: number;
  average_amount?: number;
  high_risk_count?: number;
  medium_risk_count?: number;
  low_risk_count?: number;
  // ── Actual Flask/MCP /loan_stats fields ──
  high_stress_count?: number;
  low_stress_count?: number;
  avg_interest_rate_high_stress?: number;
  avg_interest_rate_low_stress?: number;
  avg_emi_high_stress?: number;
  avg_emi_low_stress?: number;
  high_stress_rate?: number;
  [key: string]: number | string | undefined;
}

// ---------------------------------------------------------------------------
// Error type
// ---------------------------------------------------------------------------

export class ApiError extends Error {
  status: number;
  constructor(message: string, status = 0) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

// ---------------------------------------------------------------------------
// Token storage — cookie + localStorage
// ---------------------------------------------------------------------------

export function getAuthToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(TOKEN_KEY);
}

export function setAuthToken(token: string): void {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(TOKEN_KEY, token);
  // Cookie is what middleware.ts reads. 7-day expiry, root path.
  // Not HttpOnly because we set it from the client; fine for a local build.
  const week = 60 * 60 * 24 * 7;
  document.cookie = `${TOKEN_KEY}=${token}; path=/; max-age=${week}; SameSite=Lax`;
}

export function clearAuthToken(): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(TOKEN_KEY);
  document.cookie = `${TOKEN_KEY}=; path=/; max-age=0; SameSite=Lax`;
}

// ---------------------------------------------------------------------------
// Low-level request helper
// ---------------------------------------------------------------------------

async function request<T>(
  path: string,
  options: RequestInit = {},
  auth = false
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string>),
  };

  if (auth) {
    const token = getAuthToken();
    if (token) headers["Authorization"] = `Bearer ${token}`;
  }

  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}${path}`, { ...options, headers });
  } catch {
    // Network error — almost always "backend isn't running".
    throw new ApiError(
      "Can't reach the server. Make sure the backend is running.",
      0
    );
  }

  const body = await res.json().catch(() => ({}));

  if (!res.ok) {
    // Flask-JWT auth errors use `msg`, our own routes use `error`.
    const errBody = body as { error?: string; msg?: string; message?: string };
    throw new ApiError(
      errBody.error || errBody.msg || errBody.message || `Request failed (${res.status})`,
      res.status
    );
  }

  return body as T;
}

// ---------------------------------------------------------------------------
// Auth calls
// ---------------------------------------------------------------------------

export async function register(input: {
  name: string;
  email: string;
  password: string;
}): Promise<AuthUser> {
  const data = await request<{ token: string; user: AuthUser }>(
    "/auth/register",
    { method: "POST", body: JSON.stringify(input) }
  );
  setAuthToken(data.token);
  return data.user;
}

export async function login(input: {
  email: string;
  password: string;
}): Promise<AuthUser> {
  const data = await request<{ token: string; user: AuthUser }>("/auth/login", {
    method: "POST",
    body: JSON.stringify(input),
  });
  setAuthToken(data.token);
  return data.user;
}

export async function getMe(): Promise<AuthUser> {
  return request<AuthUser>("/auth/me", { method: "GET" }, true);
}

export function logout(): void {
  clearAuthToken();
}

// ---------------------------------------------------------------------------
// Data calls
// ---------------------------------------------------------------------------

export async function getLoanStats(): Promise<LoanStats> {
  return request<LoanStats>("/loan_stats", { method: "GET" });
}

export async function getStatus(taskId: string): Promise<TaskStatus> {
  return request<TaskStatus>(`/status/${taskId}`, { method: "GET" });
}

export interface UploadResult {
  message: string;
  task_id: string;
  filename: string;
}

// POST /upload — protected (JWT Bearer required). Sends the PDF plus the 8
// financial-profile form fields Flask expects:
// file, age, income, loan_amount, emi_amount, tenure_months,
// credit_score, employment_type, loan_type.
// NOTE: no Content-Type header here — the browser sets multipart/form-data
// with the correct boundary automatically.
export async function uploadContract(formData: FormData): Promise<UploadResult> {
  const token = getAuthToken();
  const headers: Record<string, string> = {};
  if (token) headers["Authorization"] = `Bearer ${token}`;

  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}/upload`, {
      method: "POST",
      headers,
      body: formData,
    });
  } catch {
    throw new ApiError(
      "Can't reach the server. Make sure the backend is running.",
      0
    );
  }

  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const errBody = body as { error?: string; msg?: string; message?: string };
    throw new ApiError(
      errBody.error || errBody.msg || errBody.message || "Upload failed",
      res.status
    );
  }

  const data = body as Partial<UploadResult>;
  if (!data.task_id) {
    throw new ApiError("Upload succeeded but no task id was returned.", res.status);
  }
  return data as UploadResult;
}
