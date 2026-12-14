import { forgetGoogle } from './auth';
import { read, write } from './storage';

const SERVER = process.env.EXPO_PUBLIC_SERVER_URL ?? 'https://mrslizzle-production.up.railway.app';
const KEY = 'device-key';
export const PRIVACY = `${SERVER}/privacy`;

export type Message = { id: number; role: 'user' | 'assistant'; text: string; proactive: boolean; at: string; replies?: string[] };
export type Item = { title: string; detail: string };
export type Tracking = {
  goals: Item[];
  habits: (Item & { state: string })[];
  paused: boolean;
};

/** `detail` is the first step, or for a checked task how he knew. Open tasks come first. */
export type Task = { id: number; title: string; detail: string; done: boolean };
export type TaskAction = 'done' | 'undo' | 'first' | 'tomorrow' | 'remove' | 'rename' | 'smaller';
export type Today = { tasks: Task[]; events: Item[]; paused: boolean };
/** `ready` once a phone has saved where it is. */
export type Place = { id: number; name: string; kind: 'visit' | 'shop'; ready: boolean };

/** Thrown when this phone is no longer connected, so the app can show the connect screen again. */
export class NotConnected extends Error {}

/** The server answered, but with a problem. */
export class ServerError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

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
  if (!response.ok) throw new ServerError(typeof data?.detail === 'string' ? data.detail : 'Something went wrong. Try again.', response.status);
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

let onTasks: ((tasks: Task[]) => void) | null = null;
/** Calls `seen` with every list the screens get, so the widget shows the same. */
export const watchTasks = (seen: (tasks: Task[]) => void) => {
  onTasks = seen;
};
const tell = <T extends { tasks: Task[] }>(data: T): T => {
  onTasks?.(data.tasks);
  return data;
};
export const getToday = async () => tell(await request<Today>('GET', '/today'));
/** Only the tasks, for the widget. */
export const getTasks = () => request<{ tasks: Task[] }>('GET', '/tasks');
export const addTask = async (title: string) => tell(await request<{ tasks: Task[] }>('POST', '/tasks', { title }));
export const changeTask = async (id: number, action: TaskAction, title = '') =>
  tell(await request<{ tasks: Task[] }>('POST', `/tasks/${id}`, { action, title }, action === 'smaller' ? 60_000 : 20_000));
export const getPlaces = async () => (await request<{ places: Place[] }>('GET', '/places')).places;
export const markPlaceReady = (id: number) => request('PUT', `/places/${id}`);
export const removePlace = (id: number) => request('DELETE', `/places/${id}`);
export const sendPlaceEvent = (id: number, event: 'arrived' | 'left', at: string) => request('POST', `/places/${id}/event`, { event, at });
export const savePushToken = (push_token: string) => request('PUT', '/push-token', { push_token });

/** Sending the same clientId again never gets a second answer, so retrying is safe. `picture` is a JPEG in base64. */
export const sendMessage = (text: string, clientId: string, spoken = false, picture = '') =>
  request<{ text: string; replies?: string[] }>('POST', '/messages', { text, spoken, client_id: clientId, picture }, 180_000);

/** `calendar`: "none" isn't possible on this server, "again" has to be connected again. `telegram` is null without Telegram. */
export type Connections = { calendar: 'none' | 'off' | 'on' | 'again'; telegram: 'always' | 'backup' | null };
export const getConnections = () => request<Connections>('GET', '/connections');
export const startCalendar = async () => (await request<{ url: string }>('POST', '/calendar/connect')).url;
export const finishCalendar = (state: string, code: string) => request<Connections>('POST', '/calendar/finish', { state, code }, 60_000);
export const disconnectCalendar = () => request<Connections>('DELETE', '/calendar');
export const setTelegram = (nudges: 'always' | 'backup') => request<Connections>('PUT', '/telegram', { nudges });
export const saveScreenTime = (on: boolean) => request('PUT', '/screen-time', { on });
export const reportScrolling = async (minutes: number) => (await request<{ nudge: boolean }>('POST', '/screen-time/noticed', { minutes })).nudge;

export const newClientId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
