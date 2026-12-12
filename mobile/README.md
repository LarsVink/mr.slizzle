# Mr. Slizzle, the app

One Expo (React Native) codebase with a separate build for Android and for iPhone. It talks to the
same server as the Telegram bot, so memory, goals, reminders and chat are shared.

- `App.tsx`: which screen is showing
- `src/screens`: connect, home and chat (`Talk`), tracking and phone settings (`Lists`)
- `src/Face.tsx`: Mr. Slizzle and his four moods
- `src/voice.ts`: listening and reading aloud, both done by the phone
- `src/notifications.ts`: nudges with answer buttons
- `src/api.ts`: the server connection
- `src/theme.ts`: Marigold colors and type, named as in the Figma file

## Connecting a phone

Send `/app` to the bot in Telegram and type the code in the app. `/app off` disconnects every phone.

## Building for Android

Needs Node 22, Android Studio and its SDK.

    npm install
    npx tsc --noEmit
    npx expo prebuild -p android --clean
    cd android
    ./gradlew assembleRelease

The file to install is `android/app/build/outputs/apk/release/app-release.apk`. Such a local build is
signed with a shared test key: fine for your own phone, not for the Play Store.

iPhone builds use `npx expo prebuild -p ios` and need a Mac, or Expo's build service.

## Notifications

1. Create a Firebase project with an Android app called `app.mrslizzle`.
2. Put its `google-services.json` in this folder and build again.
3. Put a service account key (JSON) in the server's `FIREBASE_SERVICE_ACCOUNT` variable.

Without this everything else works, and nudges keep arriving through Telegram.
