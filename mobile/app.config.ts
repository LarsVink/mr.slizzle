import { existsSync, readFileSync } from 'node:fs';
import type { ExpoConfig } from 'expo/config';

// One codebase, one build per platform. Notifications and signing in need Firebase's google-services.json
// next to this file; without it the app builds, and a phone can only be connected with a code from Telegram.
const firebase = existsSync('./google-services.json') ? { googleServicesFile: './google-services.json' } : {};

// Both are public identifiers that end up in every app. Client type 3 is the one Google sign-in needs; it
// appears in the file once Google is switched on in Firebase Authentication.
type Client = { api_key?: { current_key: string }[]; oauth_client?: { client_id: string; client_type: number }[] };
const client: Client | undefined = existsSync('./google-services.json') ? JSON.parse(readFileSync('./google-services.json', 'utf8')).client?.[0] : undefined;
const extra = {
  firebaseKey: client?.api_key?.[0]?.current_key,
  googleClientId: client?.oauth_client?.find((c) => c.client_type === 3)?.client_id,
};

// Android blocks unencrypted connections. Only a test build against a local server may use one.
const localTest = process.env.EXPO_PUBLIC_SERVER_URL?.startsWith('http://') ?? false;

const config: ExpoConfig = {
  name: 'Mr. Slizzle',
  slug: 'mr-slizzle',
  scheme: 'mrslizzle',
  version: '0.5.0',
  orientation: 'portrait',
  icon: './assets/icon.png',
  userInterfaceStyle: 'light',
  backgroundColor: '#E3ECF1',
  ios: { bundleIdentifier: 'app.mrslizzle', supportsTablet: false },
  android: {
    package: 'app.mrslizzle',
    versionCode: 8,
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
  extra,
  plugins: [
    'expo-font',
    'expo-secure-store',
    'expo-background-task',
    'expo-web-browser',
    [
      'expo-location',
      {
        isAndroidBackgroundLocationEnabled: true,
        isAndroidForegroundServiceEnabled: false, // watching a few places needs no constant tracking
        locationWhenInUsePermission: 'Mr. Slizzle uses your location to remember a place you choose, such as your gym.',
        locationAlwaysAndWhenInUsePermission: 'Mr. Slizzle notices when you arrive at a place you chose, such as your gym. Your location stays on this phone.',
      },
    ],
    [
      'react-native-android-widget',
      {
        fonts: ['500Medium', '600SemiBold', '700Bold'].map((name) => `./node_modules/@expo-google-fonts/familjen-grotesk/${name}/FamiljenGrotesk_${name}.ttf`),
        widgets: [
          {
            name: 'Today', // also in src/widget.tsx
            label: 'Mr. Slizzle',
            description: 'The first thing to do. Check it off, or tap his face to talk.',
            previewImage: './assets/widget-preview.png', // a picture of the widget itself
            minWidth: '110dp',
            minHeight: '56dp',
            targetCellWidth: 4,
            targetCellHeight: 2,
            resizeMode: 'horizontal|vertical',
            widgetCategory: 'home_screen|not_keyguard', // tasks are nobody else's business on a lock screen
            updatePeriodMillis: 30 * 60_000, // the shortest Android allows
          },
        ],
      },
    ],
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
