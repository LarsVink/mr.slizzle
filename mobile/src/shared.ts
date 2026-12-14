import Phone, { type SharedItem } from '../modules/phone';

/** What someone sends to Mr. Slizzle with the Share button of another app. It goes into the chat as a message. */
export type Share = { text: string; picture?: string; problem?: string };

const MAX = 3900; // the server takes 4000

// The server's app/coach/prompt.md knows these first words.
export function asMessage({ text, title, isPicture, picture }: SharedItem): Share | null {
  const words = (title && !text.includes(title) ? `${title}\n${text}` : text).trim().slice(0, MAX);
  if (isPicture) return picture ? { text: `Shared a picture.${words ? ` ${words}` : ''}`, picture } : { text: '', problem: "I couldn't open that picture. Try a screenshot of it." };
  return words ? { text: `Shared from another app:\n${words}` } : null;
}

/** Calls `take` with everything that is shared, also when that is what started the app. */
export function onShare(take: (share: Share) => void): () => void {
  if (!Phone) return () => {};
  const phone = Phone;
  const look = () =>
    void phone
      .takeShared()
      .then((item) => {
        const share = item && asMessage(item);
        if (share) take(share);
      })
      .catch(() => {});
  const sub = phone.addListener('onArrival', look);
  look();
  return () => sub.remove();
}
