# Mr. Slizzle, the app

One Expo (React Native) codebase with a separate build for Android and for iPhone. It talks to the
same server as the Telegram bot, so memory, goals, reminders and chat are shared.

- `App.tsx`: which screen is showing
- `src/screens`: connect, home and chat (`Talk`), the task list (`Today`), goals, habits and phone settings (`Lists`), saving a place (`Spot`)
- `src/Face.tsx`: Mr. Slizzle and his four moods
- `src/voice.ts`: listening and reading aloud, both done by the phone
- `src/notifications.ts`: nudges with answer buttons
- `src/places.ts`: noticing a place such as the gym; where it is stays on the phone
- `src/api.ts`: the server connection
- `src/theme.ts`: Marigold colors and type, named as in the Figma file

## Signing in

People sign in with Google or email. `src/auth.ts` talks to Firebase Authentication, and the server swaps the result for
the phone's own key. The owner can also send `/app` to the bot in Telegram and type the code in the app; Settings > Add a
login then gives that account a login. `/app off` disconnects the owner's phones.

In the Firebase console, once:

1. Authentication > Sign-in method: switch on Email/Password and Google.
2. Project settings > the Android app: add the SHA-1 fingerprint of the key the app is signed with (`keytool -list -v -keystore ...`).
3. Download `google-services.json` again, put it in this folder and build.

## Places

After "this is my gym" in the chat, the app offers a button to save the spot (`Spot`). Android (or iOS) then watches it with a
geofence of 150 meters, also when the app is closed, and `src/places.ts` reports only "arrived" and "left". The server does the
rest in `app/places.py`. It needs the location permission "Allow all the time". Google Play asks for a declaration and a short
video about that before an app with background location can be published.

## Building for Android

Needs Node 22, Android Studio and its SDK.

    npm install
    npx tsc --noEmit
    npx expo prebuild -p android --clean
    cd android
    ./gradlew assembleRelease

The file to install is `android/app/build/outputs/apk/release/app-release.apk`. Such a local build is
signed with a shared test key: fine for your own phone, not for the Play Store.

On Windows the build can fail with "Filename longer than 260 characters". Copy this folder to a short
path such as `D:/app`, and let CMake use ninja 1.12 or newer (`-DCMAKE_MAKE_PROGRAM=...`); the one in
the Android SDK can't handle long paths. `-PreactNativeArchitectures=arm64-v8a` builds for real phones
only and is much faster. `-Pandroid.ndkVersion=...` uses an NDK you already have.

iPhone builds use `npx expo prebuild -p ios` and need a Mac, or Expo's build service.

## Notifications

1. Create a Firebase project with an Android app called `app.mrslizzle`.
2. Put its `google-services.json` in this folder and build again.
3. Put a service account key (JSON) in the server's `FIREBASE_SERVICE_ACCOUNT` variable.

Without this everything else works, and nudges keep arriving through Telegram.
