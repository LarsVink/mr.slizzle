import { type ComponentRef, useRef } from 'react';
import { Platform, StyleSheet, Text, TextInput, View } from 'react-native';
import { color, font, type } from './theme';
import { Icon, IconButton } from './ui';
import type { Listening } from './voice';

/** The field at the bottom: type, or talk. Without `onMic` it only invites typing. */
export function Composer(p: {
  draft: string;
  setDraft: (text: string) => void;
  placeholder: string;
  label: string;
  onSubmit: () => void;
  voice: Listening;
  onMic?: () => void;
  onFocus?: () => void;
  /** One line, and the keyboard's own button adds it. */
  single?: boolean;
}) {
  const input = useRef<ComponentRef<typeof TextInput>>(null);
  if (p.voice.listening) {
    return (
      <View style={[s.composer, { backgroundColor: color.button }]}>
        <Wave volume={p.voice.volume} />
        <Text style={[type.label, { flex: 1 }]}>Listening</Text>
        <IconButton
          icon="keyboard"
          label="Type instead"
          background="transparent"
          size={52}
          onPress={() => {
            p.setDraft(p.voice.heard);
            p.voice.cancel();
            setTimeout(() => input.current?.focus(), 80);
          }}
        />
        <IconButton icon="check" label="Done talking" size={52} onPress={p.voice.finish} />
      </View>
    );
  }
  return (
    <View style={s.composer}>
      <TextInput
        ref={input}
        value={p.draft}
        onChangeText={p.setDraft}
        onFocus={p.onFocus}
        placeholder={p.placeholder}
        placeholderTextColor={color.inkSoft}
        accessibilityLabel={p.label}
        multiline={!p.single}
        maxLength={p.single ? 200 : 4000}
        rows={Platform.OS === 'web' && !p.single ? 1 : undefined}
        submitBehavior={p.single ? 'submit' : undefined}
        returnKeyType={p.single ? 'done' : undefined}
        onSubmitEditing={p.single ? p.onSubmit : undefined}
        style={s.input}
      />
      {p.draft.trim() ? (
        <IconButton icon="send" label={p.single ? 'Add' : 'Send'} background={color.button} size={52} onPress={p.onSubmit} />
      ) : p.onMic ? (
        <IconButton icon="mic" label="Talk" background={color.button} size={52} onPress={p.onMic} />
      ) : (
        <View style={s.hint}>
          <Icon name="keyboard" />
        </View>
      )}
    </View>
  );
}

const bars = [0.35, 0.6, 1, 0.7, 0.45, 0.9, 0.55, 0.8, 0.4];
const Wave = ({ volume }: { volume: number }) => (
  <View style={s.wave} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
    {bars.map((b, i) => (
      <View key={i} style={{ width: 3, height: 5 + 22 * b * volume, borderRadius: 2, backgroundColor: color.onButton }} />
    ))}
  </View>
);

const s = StyleSheet.create({
  composer: { flexDirection: 'row', alignItems: 'flex-end', backgroundColor: color.paper, borderRadius: 32, padding: 6, paddingLeft: 22, minHeight: 64, gap: 6 },
  input: { flex: 1, minHeight: 52, maxHeight: 140, paddingVertical: 12, paddingHorizontal: 0, fontFamily: font.medium, fontSize: 17, color: color.ink, textAlignVertical: 'center', ...(Platform.OS === 'web' ? ({ outlineStyle: 'none' } as object) : {}) },
  hint: { width: 52, height: 52, alignItems: 'center', justifyContent: 'center' },
  wave: { flexDirection: 'row', alignItems: 'center', gap: 3, height: 52, marginRight: 8 },
});
