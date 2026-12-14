import { useState } from 'react';
import { Linking, Text, View } from 'react-native';
import { NotConnected, type Place } from '../api';
import { NeedsPermission, saveSpot } from '../places';
import { type } from '../theme';
import { BigButton, Page } from '../ui';

const pad = { paddingHorizontal: 8 };

/** Says what location is used for before the phone asks for it, then remembers where the place is. */
export function Spot({ place, onDone, onDisconnected }: { place: Place; onDone: () => void; onDisconnected: () => void }) {
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [problem, setProblem] = useState<{ text: string; settings: boolean } | null>(null);
  const shop = place.kind === 'shop';

  const save = async () => {
    setBusy(true);
    setProblem(null);
    try {
      await saveSpot(place);
      setSaved(true);
    } catch (error) {
      if (error instanceof NotConnected) return onDisconnected();
      setProblem({ text: (error as Error).message, settings: error instanceof NeedsPermission });
    } finally {
      setBusy(false);
    }
  };

  if (saved) {
    return (
      <Page title="Got it." onBack={onDone} footer={<BigButton label="Back to the chat" onPress={onDone} />}>
        <Text style={[type.chat, pad]}>
          {shop ? `When you walk into ${place.name} and there's something to buy, I'll send it to you.` : `When you stay at ${place.name} for 20 minutes, I'll check it off.`}
        </Text>
      </Page>
    );
  }
  return (
    <Page
      title={`Are you at ${place.name} now?`}
      onBack={onDone}
      footer={
        <View style={{ gap: 8 }}>
          <BigButton label={busy ? 'Looking around' : "Yes, I'm here"} onPress={() => void save()} disabled={busy} />
          <BigButton label="Not now" quiet onPress={onDone} />
        </View>
      }
    >
      <View style={[pad, { gap: 14 }]}>
        <Text style={type.chat}>
          Then I'll remember this spot. {shop ? "When you arrive and there's something to buy, I send you the list." : 'When you stay for 20 minutes, I check it off for you.'}
        </Text>
        <Text style={type.chat}>
          Mr. Slizzle uses your location to notice this, also when the app is closed or not in use. That's why your phone asks to allow it all the time.
        </Text>
        <Text style={type.chat}>Where you are stays on your phone. I only hear that you arrived or left.</Text>
        {!!problem && (
          <Text style={type.label} accessibilityLiveRegion="polite">
            {problem.text}
          </Text>
        )}
        {problem?.settings && <BigButton label="Open settings" quiet onPress={() => void Linking.openSettings()} />}
      </View>
    </Page>
  );
}
