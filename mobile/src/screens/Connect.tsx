import { useEffect, useState, type ComponentProps } from 'react';
import { BackHandler, Linking, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { addLogin, connect, PRIVACY, startSession } from '../api';
import { canUseGoogle, sendConfirmationAgain, sendPasswordReset, signIn, signInWithGoogle, signUp, Unconfirmed } from '../auth';
import { Face } from '../Face';
import { color, font, type } from '../theme';
import { BigButton, IconButton } from '../ui';

type Step = 'start' | 'create' | 'signIn' | 'confirm' | 'code';

const Field = (p: ComponentProps<typeof TextInput>) => <TextInput placeholderTextColor={color.inkSoft} autoCapitalize="none" autoCorrect={false} {...p} style={[s.input, p.style]} />;

const Link = ({ label, onPress }: { label: string; onPress: () => void }) => (
  <Pressable onPress={onPress} accessibilityRole="button" hitSlop={6} style={({ pressed }) => [s.link, pressed && { opacity: 0.6 }]}>
    <Text style={[type.label, { textDecorationLine: 'underline' }]}>{label}</Text>
  </Pressable>
);

/**
 * Signing up and in: with Google, with email, or with a code from Telegram.
 * With `onCancel` it adds a login to the account this phone already has.
 */
export function Connect({ onConnected, onCancel }: { onConnected: () => void; onCancel?: () => void }) {
  const adding = !!onCancel;
  const [step, setStep] = useState<Step>('start');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');

  const go = (next: Step) => {
    setNote('');
    setStep(next);
  };

  useEffect(() => {
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      if (step === 'start' && !onCancel) return false;
      if (step === 'start') onCancel?.();
      else go('start');
      return true;
    });
    return () => sub.remove();
  }, [step, onCancel]);

  /** Runs one step, and shows what went wrong in his words. */
  const attempt = async (work: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setNote('');
    try {
      await work();
    } catch (error) {
      if (error instanceof Unconfirmed && step !== 'confirm') setStep('confirm');
      setNote((error as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const finish = async (token: string) => {
    await (adding ? addLogin(token) : startSession(token, Platform.OS));
    onConnected();
  };
  const withGoogle = () =>
    attempt(async () => {
      const token = await signInWithGoogle();
      if (token) await finish(token);
    });
  const withEmail = () => attempt(async () => finish(await signIn(email.trim(), password)));
  const create = () =>
    attempt(async () => {
      await signUp(email.trim(), password);
      setStep('confirm');
    });
  const withCode = () =>
    attempt(async () => {
      await connect(code, Platform.OS);
      onConnected();
    });

  const filled = email.includes('@') && password.length > 0;
  const message = !!note && (
    <Text style={type.label} accessibilityLiveRegion="polite">
      {note}
    </Text>
  );
  const emailField = (
    <Field value={email} onChangeText={setEmail} placeholder="Email" accessibilityLabel="Email" keyboardType="email-address" autoComplete="email" maxLength={320} />
  );

  if (step === 'start')
    return (
      <ScrollView contentContainerStyle={s.page} keyboardShouldPersistTaps="handled">
        <View>
          {adding && <View style={s.back}><IconButton icon="back" label="Back" onPress={onCancel} /></View>}
          <Text style={type.headline} accessibilityRole="header">
            {adding ? 'So I can find you again.' : "I'm Mr. Slizzle. I live in your phone now."}
          </Text>
        </View>
        <View style={s.face}>
          <Face mood="resting" />
        </View>
        <View style={s.stack}>
          <Text style={[type.message, { color: color.inkSoft }]}>
            {adding ? 'With a login you can get everything back on a new phone.' : "I'm an AI coach for people with ADHD, not a therapist."}
          </Text>
          {message}
          {canUseGoogle && <BigButton label="Continue with Google" onPress={withGoogle} disabled={busy} />}
          <BigButton label="Continue with email" onPress={() => go('create')} disabled={busy} quiet={canUseGoogle} />
          {!adding && <Link label="I have a code from Telegram" onPress={() => go('code')} />}
          <Text style={type.small}>
            What you tell me is stored on my server and read by the AI that writes my answers (Claude, by Anthropic). By continuing you agree to that, and confirm you're 16 or older.{' '}
            <Text style={s.inline} accessibilityRole="link" onPress={() => void Linking.openURL(PRIVACY)}>
              How I handle your data
            </Text>
          </Text>
        </View>
      </ScrollView>
    );

  return (
    <ScrollView contentContainerStyle={s.form} keyboardShouldPersistTaps="handled">
      <View style={s.back}>
        <IconButton icon="back" label="Back" onPress={() => go('start')} />
      </View>
      {step === 'create' && (
        <>
          <Text style={type.headline} accessibilityRole="header">Nice to meet you.</Text>
          {emailField}
          <Field value={password} onChangeText={setPassword} onSubmitEditing={create} placeholder="New password" accessibilityLabel="New password" secureTextEntry autoComplete="new-password" maxLength={200} />
          {message}
          <BigButton label={busy ? 'One moment' : 'Create my account'} onPress={create} disabled={!filled || busy} />
          <Link label="I already have an account" onPress={() => go('signIn')} />
        </>
      )}
      {step === 'signIn' && (
        <>
          <Text style={type.headline} accessibilityRole="header">Ah, you again.</Text>
          {emailField}
          <Field value={password} onChangeText={setPassword} onSubmitEditing={withEmail} placeholder="Password" accessibilityLabel="Password" secureTextEntry autoComplete="current-password" maxLength={200} />
          {message}
          <BigButton label={busy ? 'One moment' : 'Sign in'} onPress={withEmail} disabled={!filled || busy} />
          <Link
            label="I forgot my password"
            onPress={() =>
              attempt(async () => {
                await sendPasswordReset(email.trim());
                setNote("If that address has an account, there's an email on its way to set a new password.");
              })
            }
          />
          <Link label="I'm new here" onPress={() => go('create')} />
        </>
      )}
      {step === 'confirm' && (
        <>
          <Text style={type.headline} accessibilityRole="header">Check your email.</Text>
          <Text style={type.message}>I sent a link to {email.trim()}. Open it, then come back here. It sometimes hides in the spam folder.</Text>
          {message}
          <BigButton label={busy ? 'One moment' : "I've opened it"} onPress={withEmail} disabled={busy} />
          <Link
            label="Send it again"
            onPress={() =>
              attempt(async () => {
                await sendConfirmationAgain(email.trim(), password);
                setNote('Sent again.');
              })
            }
          />
        </>
      )}
      {step === 'code' && (
        <>
          <Text style={type.headline} accessibilityRole="header">Your code, please.</Text>
          <Text style={[type.message, { color: color.inkSoft }]}>Send /app to me in Telegram and type the code here.</Text>
          <Field value={code} onChangeText={setCode} onSubmitEditing={withCode} placeholder="Code" accessibilityLabel="Code from Telegram" autoCapitalize="characters" autoComplete="off" maxLength={12} style={s.code} />
          {message}
          <BigButton label={busy ? 'Connecting' : 'Connect'} onPress={withCode} disabled={code.replace(/[^a-z0-9]/gi, '').length !== 8 || busy} />
        </>
      )}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  page: { flexGrow: 1, paddingHorizontal: 24, paddingTop: 26, paddingBottom: 20, justifyContent: 'space-between' },
  form: { flexGrow: 1, paddingHorizontal: 24, paddingTop: 10, paddingBottom: 20, gap: 14 },
  back: { marginLeft: -4, marginBottom: 14, alignSelf: 'flex-start' },
  face: { alignItems: 'center', paddingVertical: 24 },
  stack: { gap: 14 },
  input: { backgroundColor: color.paper, borderRadius: 32, minHeight: 64, paddingHorizontal: 24, fontFamily: font.medium, fontSize: 20, color: color.ink },
  code: { fontFamily: font.semibold, fontSize: 24, letterSpacing: 2 },
  link: { minHeight: 44, alignItems: 'center', justifyContent: 'center' },
  inline: { color: color.ink, textDecorationLine: 'underline' },
});
