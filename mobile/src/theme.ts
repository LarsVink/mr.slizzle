/** The Marigold theme, with the same names as the color variables in the Figma file. */
export const color = {
  page: '#E3ECF1',
  paper: '#FFFFFF',
  ink: '#1B2733',
  inkSoft: '#4F5F6C',
  button: '#FFB21A',
  buttonEdge: '#CC7E00',
  lid: '#EE9A00',
  eye: '#FFFFFF',
  pupil: '#1B2733',
  mouth: '#1B2733',
  onButton: '#1B2733',
};

export const font = {
  medium: 'FamiljenGrotesk_500Medium',
  semibold: 'FamiljenGrotesk_600SemiBold',
  bold: 'FamiljenGrotesk_700Bold',
};

export const type = {
  headline: { fontFamily: font.bold, fontSize: 40, lineHeight: 42, letterSpacing: -0.8, color: color.ink },
  message: { fontFamily: font.medium, fontSize: 20, lineHeight: 27, letterSpacing: -0.1, color: color.ink },
  chat: { fontFamily: font.medium, fontSize: 17, lineHeight: 24, color: color.ink },
  label: { fontFamily: font.semibold, fontSize: 17, lineHeight: 22, color: color.ink },
  small: { fontFamily: font.medium, fontSize: 15, lineHeight: 20, color: color.inkSoft },
} as const;
