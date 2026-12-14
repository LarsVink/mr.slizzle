import * as WebBrowser from 'expo-web-browser';
import Phone from '../modules/phone';
import { finishCalendar, startCalendar, type Connections } from './api';

/**
 * Connecting Google Calendar. Google's page opens in the browser and comes back to the app with a code that
 * only works once, for the account that asked. The server does the rest (app/gcal.py).
 */

const RETURN = 'mrslizzle-calendar://done';

export async function finishCalendarConnection(address: string): Promise<Connections> {
  const value = (name: string) => decodeURIComponent(new RegExp(`[?&]${name}=([^&#]*)`).exec(address)?.[1] ?? '');
  const [state, code] = [value('state'), value('code')];
  if (!state || !code) throw new Error("Google didn't give me access, so nothing is connected.");
  return finishCalendar(state, code);
}

/** Opens Google's page. On Android the way back comes in through onCalendarReturn. */
export async function connectCalendar(): Promise<Connections | null> {
  const url = await startCalendar();
  if (Phone) {
    await WebBrowser.openBrowserAsync(url, { createTask: false });
    return null;
  }
  const result = await WebBrowser.openAuthSessionAsync(url, RETURN);
  return result.type === 'success' ? finishCalendarConnection(result.url) : null;
}

/** Also when Android closed the app while Google's page was open. */
export function onCalendarReturn(take: (address: string) => void): () => void {
  if (!Phone) return () => {};
  const phone = Phone;
  const look = () =>
    void phone
      .takeCalendar()
      .then((address) => address && take(address))
      .catch(() => {});
  const sub = phone.addListener('onArrival', look);
  look();
  return () => sub.remove();
}
