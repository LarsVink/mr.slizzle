import { FamiljenGrotesk_500Medium, FamiljenGrotesk_600SemiBold, FamiljenGrotesk_700Bold, useFonts } from '@expo-google-fonts/familjen-grotesk';
import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useRef, useState } from 'react';
import { AppState, BackHandler, KeyboardAvoidingView, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import { isConnected, type Place } from './src/api';
import { onCalendarReturn } from './src/calendar';
import { onTap, setUpNotifications } from './src/notifications';
import { clearPlaces } from './src/places';
import { Connect } from './src/screens/Connect';
import { Connections } from './src/screens/Connections';
import { Settings, Tracking } from './src/screens/Lists';
import { ScreenTime } from './src/screens/ScreenTime';
import { Spot } from './src/screens/Spot';
import { Talk } from './src/screens/Talk';
import { Today } from './src/screens/Today';
import { clearScreenTime, syncScreenTime } from './src/screentime';
import { onShare, type Share } from './src/shared';
import { color } from './src/theme';
import { clearWidget, onWidgetTap, refreshWidget } from './src/widget';

type Screen = 'loading' | 'connect' | 'talk' | 'today' | 'tracking' | 'settings' | 'connections' | 'screentime' | 'login' | 'spot';
const behind: Partial<Record<Screen, Screen>> = { today: 'talk', tracking: 'today', settings: 'tracking', connections: 'settings', screentime: 'connections', spot: 'talk' };

export default function App() {
  const [fontsReady, fontError] = useFonts({ FamiljenGrotesk_500Medium, FamiljenGrotesk_600SemiBold, FamiljenGrotesk_700Bold });
  const [screen, setScreen] = useState<Screen>('loading');

  const [spot, setSpot] = useState<Place | null>(null); // stays set while going back, so that leads to the chat
  const [opened, setOpened] = useState(0); // how many notifications were tapped

  // A tapped notification leads to the chat, from any screen. Someone who isn't signed in stays where they are.
  useEffect(
    () =>
      onTap(() => {
        setOpened((n) => n + 1);
        setScreen((now) => (now === 'loading' || now === 'connect' ? now : 'talk'));
      }),
    [],
  );

  // So does something shared from another app. Someone who isn't signed in yet gets to it after that.
  const [shared, setShared] = useState<Share | null>(null);
  useEffect(
    () =>
      onShare((share) => {
        setShared(share);
        setScreen((now) => (now === 'loading' || now === 'connect' ? now : 'talk'));
      }),
    [],
  );
  const sent = useCallback(() => setShared(null), []);

  // Back from Google's page. Android may have closed the app while that was open.
  const [calendar, setCalendar] = useState<string | null>(null);
  const startAt = useRef<Screen>('talk'); // what was asked for while the app was still starting
  useEffect(
    () =>
      onCalendarReturn((address) => {
        startAt.current = 'connections';
        setCalendar(address);
        setScreen((now) => (now === 'loading' || now === 'connect' ? now : 'connections'));
      }),
    [],
  );
  const calendarSeen = useCallback(() => {
    startAt.current = 'talk';
    setCalendar(null);
  }, []);

  // A tap on the widget. His face there means: listen.
  const [listen, setListen] = useState(false);
  useEffect(
    () =>
      onWidgetTap((where) => {
        startAt.current = where;
        setListen(where === 'talk');
        setScreen((now) => (now === 'loading' || now === 'connect' ? now : where));
      }),
    [],
  );
  const listening = useCallback(() => setListen(false), []);
  useEffect(() => {
    const state = AppState.addEventListener('change', (next) => next === 'background' && void refreshWidget().catch(() => {}));
    return () => state.remove();
  }, []);

  const seen = useCallback(() => setOpened(0), []);
  const enter = useCallback(() => {
    setScreen(startAt.current);
    startAt.current = 'talk';
    void setUpNotifications().catch(() => {});
    void syncScreenTime().catch(() => {});
    void refreshWidget().catch(() => {});
  }, []);
  const leave = useCallback(() => {
    startAt.current = 'talk';
    setListen(false);
    setSpot(null);
    setScreen('connect');
    void clearPlaces().catch(() => {});
    void clearScreenTime().catch(() => {});
    void clearWidget().catch(() => {});
  }, []);

  useEffect(() => {
    isConnected()
      .then((yes) => (yes ? enter() : leave()))
      .catch(leave);
  }, [enter, leave]);

  useEffect(() => {
    const back = behind[screen];
    if (!back) return;
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      setScreen(back);
      return true;
    });
    return () => sub.remove();
  }, [screen]);

  return (
    <SafeAreaProvider>
      <StatusBar style="dark" />
      <View style={{ flex: 1, backgroundColor: color.page }}>
        {(fontsReady || fontError) && screen !== 'loading' && (
          <SafeAreaView style={{ flex: 1 }}>
            <KeyboardAvoidingView behavior="padding" style={{ flex: 1 }}>
              {screen === 'connect' && <Connect onConnected={enter} />}
              {screen === 'talk' && (
                <Talk
                  opened={opened}
                  chat={spot !== null}
                  shared={shared}
                  listen={listen}
                  onListening={listening}
                  onShared={sent}
                  onOpened={seen}
                  onList={() => {
                    setSpot(null);
                    setScreen('today');
                  }}
                  onPlace={(place) => {
                    setSpot(place);
                    setScreen('spot');
                  }}
                  onDisconnected={leave}
                />
              )}
              {screen === 'spot' && spot && <Spot place={spot} onDone={() => setScreen('talk')} onDisconnected={leave} />}
              {screen === 'today' && <Today onBack={() => setScreen('talk')} onGoals={() => setScreen('tracking')} onDisconnected={leave} />}
              {screen === 'tracking' && <Tracking onBack={() => setScreen('today')} onSettings={() => setScreen('settings')} onDisconnected={leave} />}
              {screen === 'settings' && <Settings onBack={() => setScreen('tracking')} onLogin={() => setScreen('login')} onConnections={() => setScreen('connections')} onDisconnected={leave} />}
              {screen === 'connections' && (
                <Connections calendar={calendar} onCalendar={calendarSeen} onBack={() => setScreen('settings')} onScreenTime={() => setScreen('screentime')} onDisconnected={leave} />
              )}
              {screen === 'screentime' && <ScreenTime onBack={() => setScreen('connections')} onDisconnected={leave} />}
              {screen === 'login' && <Connect onConnected={() => setScreen('settings')} onCancel={() => setScreen('settings')} />}
            </KeyboardAvoidingView>
          </SafeAreaView>
        )}
      </View>
    </SafeAreaProvider>
  );
}
