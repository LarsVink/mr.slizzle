import { requireOptionalNativeModule, type NativeModule } from 'expo';

export type SharedItem = { text: string; title: string; isPicture: boolean; picture: string | null };
/** `endless`: made to keep scrolling, so ticked to begin with. */
export type PhoneApp = { id: string; name: string; endless: boolean };

declare class Phone extends NativeModule<{ onArrival: () => void }> {
  takeShared(): Promise<SharedItem | null>;
  takeCalendar(): Promise<string | null>;
  takeWidget(): Promise<string | null>;
  usageAllowed(): Promise<boolean>;
  openUsageSettings(): Promise<void>;
  usedApps(): Promise<PhoneApp[]>;
  minutesInARow(apps: string[]): Promise<number>;
}

/** Android only; null on an iPhone and in the browser. */
export default requireOptionalNativeModule<Phone>('Phone');
