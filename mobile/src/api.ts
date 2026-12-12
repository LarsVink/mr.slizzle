import { read, write } from './storage';

const SERVER = process.env.EXPO_PUBLIC_SERVER_URL ?? 'https://mrslizzle-production.up.railway.app';
const KEY = 'device-key';

export type Message = { id: number; role: 'user' | 'assistant'; text: string; proactive: boolean; at: string };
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

export async function connect(code: string, platform: string): Promise<void> {
  const { token } = await request<{ token: string }>('POST', '/pair', { code, platform, name: 'Phone' });
  key = token;
  await write(KEY, token);
}

export async function disconnect(): Promise<void> {
  try {
    await request('DELETE', '/device');
  } finally {
    key = null;
    await write(KEY, null);
  }
}

export const getMessages = async () => (await request<{ messages: Message[] }>('GET', '/messages')).messages;
export const getTracking = () => request<Tracking>('GET', '/tracking');
export const savePushToken = (push_token: string) => request('PUT', '/push-token', { push_token });

/** Sending the same clientId again never gets a second answer, so retrying is safe. */
export const sendMessage = async (text: string, clientId: string, spoken = false) =>
  (await request<{ text: string }>('POST', '/messages', { text, spoken, client_id: clientId }, 180_000)).text;

export const newClientId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
