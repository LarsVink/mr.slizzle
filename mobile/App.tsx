import { FamiljenGrotesk_500Medium, FamiljenGrotesk_600SemiBold, FamiljenGrotesk_700Bold, useFonts } from '@expo-google-fonts/familjen-grotesk';
import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useState } from 'react';
import { BackHandler, KeyboardAvoidingView, View } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import { isConnected, type Place } from './src/api';
import { onTap, setUpNotifications } from './src/notifications';
import { clearPlaces } from './src/places';
import { Connect } from './src/screens/Connect';
import { Settings, Tracking } from './src/screens/Lists';
import { Spot } from './src/screens/Spot';
import { Talk } from './src/screens/Talk';
import { Today } from './src/screens/Today';
import { color } from './src/theme';

type Screen = 'loading' | 'connect' | 'talk' | 'today' | 'tracking' | 'settings' | 'login' | 'spot';
const behind: Partial<Record<Screen, Screen>> = { today: 'talk', tracking: 'today', settings: 'tracking', spot: 'talk' };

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

  const seen = useCallback(() => setOpened(0), []);
  const enter = useCallback(() => {
    setScreen('talk');
    void setUpNotifications().catch(() => {});
  }, []);
  const leave = useCallback(() => {
    setSpot(null);
    setScreen('connect');
    void clearPlaces().catch(() => {});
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
              {screen === 'settings' && <Settings onBack={() => setScreen('tracking')} onLogin={() => setScreen('login')} onDisconnected={leave} />}
              {screen === 'login' && <Connect onConnected={() => setScreen('settings')} onCancel={() => setScreen('settings')} />}
            </KeyboardAvoidingView>
          </SafeAreaView>
        )}
      </View>
    </SafeAreaProvider>
  );
}
