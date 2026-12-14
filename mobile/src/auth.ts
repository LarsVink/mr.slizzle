import Constants from 'expo-constants';
import { Platform } from 'react-native';

/** Signing in with Firebase, over its plain web API. The result is a short-lived token our own server checks once. */

const URL = process.env.EXPO_PUBLIC_AUTH_URL ?? 'https://identitytoolkit.googleapis.com';
const { firebaseKey, googleClientId } = (Constants.expoConfig?.extra ?? {}) as { firebaseKey?: string; googleClientId?: string };

export const canUseGoogle = Platform.OS === 'android' && !!googleClientId;

const problems: Record<string, string> = {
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
    throw new Error("Google sign-in didn't work on this phone. Try again in a minute.");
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
