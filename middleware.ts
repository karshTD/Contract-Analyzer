import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

// Routes that require the user to be authenticated
const PROTECTED = ["/dashboard", "/analysis"];

// Routes only for unauthenticated users (redirect away if already logged in)
const AUTH_ONLY = ["/login", "/register"];

/**
 * Best-effort JWT check. Returns true when the token is missing, malformed,
 * or carries an `exp` claim that is already past.
 *
 * NOTE: the Flask backend currently issues non-expiring tokens
 * (JWT_ACCESS_TOKEN_EXPIRES = False), so tokens without an `exp` claim are
 * treated as valid here. If the backend ever starts expiring tokens, this
 * check will catch them without any frontend change.
 */
function isTokenInvalid(token: string | undefined): boolean {
  if (!token) return true;
  const parts = token.split(".");
  if (parts.length !== 3) return true;
  try {
    const payload = JSON.parse(
      Buffer.from(parts[1], "base64url").toString("utf8")
    ) as { exp?: unknown };
    if (payload.exp === undefined) return false; // non-expiring token
    return typeof payload.exp !== "number" || payload.exp * 1000 <= Date.now();
  } catch {
    return true; // undecodable payload → don't trust it
  }
}

export function middleware(request: NextRequest) {
  const rawToken = request.cookies.get("auth_token")?.value;
  const token = rawToken && !isTokenInvalid(rawToken) ? rawToken : undefined;
  const { pathname } = request.nextUrl;

  const isProtected = PROTECTED.some((p) => pathname.startsWith(p));
  const isAuthOnly = AUTH_ONLY.some((p) => pathname.startsWith(p));

  // Stale/garbage cookie: clear it so client + middleware agree, then
  // treat the user as logged out.
  if (rawToken && !token) {
    const res =
      isProtected || isAuthOnly
        ? NextResponse.redirect(new URL("/login", request.url))
        : NextResponse.next();
    res.cookies.set("auth_token", "", { path: "/", maxAge: 0 });
    return res;
  }

  // Unauthenticated user trying to access a protected page → redirect to /login
  if (isProtected && !token) {
    const loginUrl = new URL("/login", request.url);
    loginUrl.searchParams.set("redirect", pathname);
    return NextResponse.redirect(loginUrl);
  }

  // Authenticated user trying to access login/register → redirect to /dashboard
  if (isAuthOnly && token) {
    return NextResponse.redirect(new URL("/dashboard", request.url));
  }

  return NextResponse.next();
}

export const config = {
  // Run on all pages except static files and Next internals
  matcher: ["/((?!_next/static|_next/image|favicon.ico|.*\\.png$|.*\\.svg$).*)"],
};
