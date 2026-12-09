// Sign-in for the local stack. The API answers 401 until it gets a bearer token; for ENV=local it also
// offers `POST /v1/auth/dev-token` (development users from policies/identity.yaml). The first 401 of a
// session triggers that login and the request is repeated once; against an API without the dev login
// (production uses Cognito) the 401 simply reaches the screen.
import { useSyncExternalStore } from 'react'

export interface Session {
  user: string
  roles: string[]
  token: string
}

const DEFAULT_USER = 'ana'
const listeners = new Set<() => void>()
let session: Session | null = null
let users: Record<string, string[]> = {}
let snapshot: { session: Session | null; users: Record<string, string[]> } = { session, users }
let inFlight: Promise<boolean> | null = null

function publish() {
  snapshot = { session, users }
  listeners.forEach((l) => l())
}

export function useAuth() {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => snapshot,
  )
}

async function loadUsers() {
  try {
    const response = await fetch('/v1/auth/dev-users')
    if (response.ok) {
      users = (await response.json()) as Record<string, string[]>
      publish()
    }
  } catch {
    // the list only feeds the user switcher
  }
}

/** Log in as a development user; false when this API has no development login. */
export function login(username: string): Promise<boolean> {
  inFlight ??= (async () => {
    try {
      const response = await fetch('/v1/auth/dev-token', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username }),
      })
      if (!response.ok) return false
      const body = (await response.json()) as { access_token: string; subject: string; roles: string[] }
      session = { user: body.subject, roles: body.roles, token: body.access_token }
      publish()
      void loadUsers()
      return true
    } catch {
      return false
    } finally {
      inFlight = null
    }
  })()
  return inFlight
}

function withToken(init: RequestInit): RequestInit {
  if (!session) return init
  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${session.token}`)
  return { ...init, headers }
}

/** fetch with the session's token; one login and one retry on the first 401. */
export async function authedFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const first = await fetch(input, withToken(init))
  if (first.status !== 401) return first
  if (!(await login(session?.user ?? DEFAULT_USER))) return first
  return fetch(input, withToken(init))
}

/** Forget the session (sign out); the next 401 logs in again. */
export function logout() {
  session = null
  users = {}
  publish()
}
