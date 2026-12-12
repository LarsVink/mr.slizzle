import { useState } from 'react';
import { Platform, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { connect } from '../api';
import { Face } from '../Face';
import { color, font, type } from '../theme';
import { BigButton } from '../ui';

/** First start: he introduces himself, and the one-time code from Telegram connects this phone. */
export function Connect({ onConnected }: { onConnected: () => void }) {
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const ready = code.replace(/[^a-z0-9]/gi, '').length === 8;

  const submit = async () => {
    if (!ready || busy) return;
    setBusy(true);
    setProblem('');
    try {
      await connect(code, Platform.OS);
      onConnected();
    } catch (error) {
      setProblem((error as Error).message);
      setBusy(false);
    }
  };

  return (
    <ScrollView contentContainerStyle={s.page} keyboardShouldPersistTaps="handled">
      <Text style={type.headline} accessibilityRole="header">
        I'm Mr. Slizzle. I live in your phone now.
      </Text>
      <View style={s.face}>
        <Face mood="resting" />
      </View>
      <View style={{ gap: 14 }}>
        <Text style={[type.message, { color: color.inkSoft }]}>I'm an AI, not a therapist. Send /app to me in Telegram and type the code here.</Text>
        <TextInput
          value={code}
          onChangeText={setCode}
          onSubmitEditing={submit}
          placeholder="Code"
          placeholderTextColor={color.inkSoft}
          accessibilityLabel="Code from Telegram"
          autoCapitalize="characters"
          autoCorrect={false}
          autoComplete="off"
          maxLength={12}
          style={s.input}
        />
        {!!problem && (
          <Text style={type.label} accessibilityLiveRegion="polite">
            {problem}
          </Text>
        )}
        <BigButton label={busy ? 'Connecting' : 'Connect'} onPress={submit} disabled={!ready || busy} />
      </View>
    </ScrollView>
  );
}

const s = StyleSheet.create({
  page: { flexGrow: 1, paddingHorizontal: 24, paddingTop: 26, paddingBottom: 20, justifyContent: 'space-between' },
  face: { alignItems: 'center', paddingVertical: 24 },
  input: { backgroundColor: color.paper, borderRadius: 32, minHeight: 64, paddingHorizontal: 24, fontFamily: font.semibold, fontSize: 24, letterSpacing: 2, color: color.ink },
});
