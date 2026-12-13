import Constants from 'expo-constants';
import { Platform } from 'react-native';

/** Signing in with Firebase, over its plain web API. The result is a short-lived token our own server checks once. */

const URL = process.env.EXPO_PUBLIC_AUTH_URL ?? 'https://identitytoolkit.googleapis.com';
const { firebaseKey, googleClientId } = (Constants.expoConfig?.extra ?? {}) as { firebaseKey?: string; googleClientId?: string };

export const canUseGoogle = Platform.OS === 'android' && !!googleClientId;

/** The email address still has to be confirmed. */
export class Unconfirmed extends Error {}

const problems: Record<string, string> = {
  EMAIL_EXISTS: 'That email already has an account. Sign in instead.',
  INVALID_LOGIN_CREDENTIALS: "That email and password don't match.",
  INVALID_PASSWORD: "That email and password don't match.",
  EMAIL_NOT_FOUND: "That email and password don't match.",
  INVALID_EMAIL: "That doesn't look like an email address.",
  MISSING_EMAIL: 'Fill in your email address first.',
  WEAK_PASSWORD: 'Use a password of at least 8 characters.',
  PASSWORD_DOES_NOT_MEET_REQUIREMENTS: 'Use a longer password, with letters and numbers.',
  USER_DISABLED: 'This account is switched off.',
  TOO_MANY_ATTEMPTS_TRY_LATER: 'Too many tries. Wait a few minutes and try again.',
  OPERATION_NOT_ALLOWED: "This way of signing in isn't switched on yet.",
  CONFIGURATION_NOT_FOUND: "This way of signing in isn't switched on yet.",
};

async function call<T>(action: string, body: object): Promise<T> {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 20_000);
  let response: Response;
  try {
    response = await fetch(`${URL}/v1/accounts:${action}?key=${firebaseKey ?? ''}`, {
      method: 'POST',
      signal: abort.signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("I can't reach the sign-in service. Check your connection and try again.");
  } finally {
    clearTimeout(timer);
  }
  const data = await response.json().catch(() => null);
  if (response.ok) return data as T;
  const code = String(data?.error?.message ?? '').split(/[ :]/)[0];
  throw new Error(problems[code] ?? 'Signing in went wrong. Try again.');
}

type Token = { idToken: string };
const confirmMail = (idToken: string) => call('sendOobCode', { requestType: 'VERIFY_EMAIL', idToken });

export async function signUp(email: string, password: string): Promise<void> {
  if (password.length < 8) throw new Error(problems.WEAK_PASSWORD);
  const { idToken } = await call<Token>('signUp', { email, password, returnSecureToken: true });
  await confirmMail(idToken);
}

export async function signIn(email: string, password: string): Promise<string> {
  const { idToken } = await call<Token>('signInWithPassword', { email, password, returnSecureToken: true });
  const { users } = await call<{ users?: { emailVerified?: boolean }[] }>('lookup', { idToken });
  if (!users?.[0]?.emailVerified) throw new Unconfirmed("Your email address isn't confirmed yet. Open the link in my email first.");
  return idToken;
}

export async function sendConfirmationAgain(email: string, password: string): Promise<void> {
  const { idToken } = await call<Token>('signInWithPassword', { email, password, returnSecureToken: true });
  await confirmMail(idToken);
}

export const sendPasswordReset = (email: string) => call('sendOobCode', { requestType: 'PASSWORD_RESET', email });

// Loaded only when used: the library has no browser version, which previews need.
const google = () => (require('@react-native-google-signin/google-signin') as typeof import('@react-native-google-signin/google-signin')).GoogleSignin;

/** Returns null when the person closes Google's window. */
export async function signInWithGoogle(): Promise<string | null> {
  const client = google();
  client.configure({ webClientId: googleClientId });
  let theirs: string | null;
  try {
    await client.hasPlayServices();
    const result = await client.signIn();
    if (result.type !== 'success') return null;
    theirs = result.data.idToken;
  } catch {
    throw new Error("Google sign-in didn't work on this phone. Try again, or use your email.");
  }
  const postBody = `id_token=${encodeURIComponent(theirs ?? '')}&providerId=google.com`;
  return (await call<Token>('signInWithIdp', { postBody, requestUri: 'http://localhost', returnSecureToken: true })).idToken;
}

/** So the next sign-in asks which Google account to use. */
export async function forgetGoogle(): Promise<void> {
  if (!canUseGoogle) return;
  const client = google();
  client.configure({ webClientId: googleClientId });
  await client.signOut().catch(() => {});
}
