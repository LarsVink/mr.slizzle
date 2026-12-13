import { forgetGoogle } from './auth';
import { read, write } from './storage';

const SERVER = process.env.EXPO_PUBLIC_SERVER_URL ?? 'https://mrslizzle-production.up.railway.app';
const KEY = 'device-key';
export const PRIVACY = `${SERVER}/privacy`;

export type Message = { id: number; role: 'user' | 'assistant'; text: string; proactive: boolean; at: string; replies?: string[] };
export type Item = { title: string; detail: string };
export type Tracking = {
  today: (Item & { kind: 'event' | 'task' | 'reminder' })[];
  goals: Item[];
  habits: (Item & { state: string })[];
  paused: boolean;
};

/** Thrown when this phone is no longer connected, so the app can show the connect screen again. */
export class NotConnected extends Error {}

let key: string | null = null;

export async function isConnected(): Promise<boolean> {
  key ??= await read(KEY);
  return key !== null;
}

async function request<T>(method: string, path: string, body?: object, timeout = 20_000): Promise<T> {
  key ??= await read(KEY);
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeout);
  let response: Response;
  try {
    response = await fetch(`${SERVER}/api${path}`, {
      method,
      signal: abort.signal,
      headers: { 'Content-Type': 'application/json', ...(key ? { Authorization: `Bearer ${key}` } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error("I can't reach my server. Check your connection and try again.");
  } finally {
    clearTimeout(timer);
  }
  if (response.status === 401) {
    key = null;
    await write(KEY, null);
    throw new NotConnected();
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof data?.detail === 'string' ? data.detail : 'Something went wrong. Try again.');
  return data as T;
}

async function keep({ token }: { token: string }): Promise<void> {
  key = token;
  await write(KEY, token);
}

async function forget(): Promise<void> {
  key = null;
  await write(KEY, null);
  await forgetGoogle();
}

/** With a one-time code from Telegram. */
export const connect = async (code: string, platform: string) => keep(await request('POST', '/pair', { code, platform, name: 'Phone' }));

/** Sign in or sign up, with a token from auth.ts. */
export const startSession = async (id_token: string, platform: string) =>
  keep(await request('POST', '/session', { id_token, platform, name: 'Phone', timezone: Intl.DateTimeFormat().resolvedOptions().timeZone ?? '' }));

/** `login` is null for a phone that was connected with a code and has no login yet. */
export type Account = { login: string | null; telegram: boolean };
export const getAccount = () => request<Account>('GET', '/account');
export const addLogin = (id_token: string) => request('POST', '/account/login', { id_token });

export async function disconnect(): Promise<void> {
  try {
    await request('DELETE', '/device');
  } finally {
    await forget();
  }
}

/** Deletes everything on the server. Throws, and keeps this phone signed in, when that didn't work. */
export async function deleteAccount(): Promise<void> {
  await request('DELETE', '/account', undefined, 60_000);
  await forget();
}

export const getMessages = async () => (await request<{ messages: Message[] }>('GET', '/messages')).messages;
export const getTracking = () => request<Tracking>('GET', '/tracking');
export const savePushToken = (push_token: string) => request('PUT', '/push-token', { push_token });

/** Sending the same clientId again never gets a second answer, so retrying is safe. */
export const sendMessage = (text: string, clientId: string, spoken = false) =>
  request<{ text: string; replies?: string[] }>('POST', '/messages', { text, spoken, client_id: clientId }, 180_000);

export const newClientId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
