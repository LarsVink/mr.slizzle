import * as SecureStore from 'expo-secure-store';
import { Platform } from 'react-native';

/** The phone's encrypted storage. The web version is only used to preview the app while developing. */
const web = Platform.OS === 'web';

export async function read(key: string): Promise<string | null> {
  return web ? localStorage.getItem(key) : SecureStore.getItemAsync(key);
}

export async function write(key: string, value: string | null): Promise<void> {
  if (web) {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } else if (value === null) await SecureStore.deleteItemAsync(key);
  // On an iPhone this keeps it readable while the phone is locked, for what happens in the background.
  else await SecureStore.setItemAsync(key, value, { keychainAccessible: SecureStore.AFTER_FIRST_UNLOCK });
}
