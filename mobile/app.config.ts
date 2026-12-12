import { existsSync } from 'node:fs';
import type { ExpoConfig } from 'expo/config';

// One codebase, one build per platform. Notifications need Firebase's google-services.json next to
// this file; without it the app builds and works, and Telegram keeps delivering the nudges.
const firebase = existsSync('./google-services.json') ? { googleServicesFile: './google-services.json' } : {};

// Android blocks unencrypted connections. Only a test build against a local server may use one.
const localTest = process.env.EXPO_PUBLIC_SERVER_URL?.startsWith('http://') ?? false;

const config: ExpoConfig = {
  name: 'Mr. Slizzle',
  slug: 'mr-slizzle',
  scheme: 'mrslizzle',
  version: '0.1.1',
  orientation: 'portrait',
  icon: './assets/icon.png',
  userInterfaceStyle: 'light',
  backgroundColor: '#E3ECF1',
  ios: { bundleIdentifier: 'app.mrslizzle', supportsTablet: false },
  android: {
    package: 'app.mrslizzle',
    versionCode: 2,
    softwareKeyboardLayoutMode: 'resize',
    allowBackup: false,
    // Libraries ask for these, but the app doesn't use them.
    blockedPermissions: [
      'android.permission.SYSTEM_ALERT_WINDOW',
      'android.permission.READ_EXTERNAL_STORAGE',
      'android.permission.WRITE_EXTERNAL_STORAGE',
    ],
    adaptiveIcon: { backgroundColor: '#E3ECF1', foregroundImage: './assets/adaptive-icon.png', monochromeImage: './assets/mono-icon.png' },
    ...firebase,
  },
  web: { favicon: './assets/icon.png' },
  plugins: [
    'expo-font',
    'expo-secure-store',
    ['expo-notifications', { icon: './assets/mono-icon.png', color: '#CC7E00', defaultChannel: 'nudges' }],
    [
      'expo-speech-recognition',
      {
        microphonePermission: 'Mr. Slizzle listens only while you hold a conversation with him.',
        speechRecognitionPermission: 'Your speech is turned into text so Mr. Slizzle can read it.',
      },
    ],
    ...(localTest ? [['expo-build-properties', { android: { usesCleartextTraffic: true } }] as [string, object]] : []),
  ],
};

export default config;
