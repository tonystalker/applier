import type { Metadata } from "next";
import { Instrument_Serif, Inter, JetBrains_Mono } from "next/font/google";
import { MotionProvider } from "@/components/ui/motion-provider";
import "./globals.css";

const inter = Inter({
  subsets: ["latin"],
  variable: "--font-sans",
  display: "swap",
});

const instrumentSerif = Instrument_Serif({
  subsets: ["latin"],
  weight: "400",
  style: ["normal", "italic"],
  variable: "--font-serif",
  display: "swap",
});

const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Outreach Copilot | Voice-First Outreach That Gets Replies",
  description:
    "Skip the ATS queue. Text your copilot in iMessage, Slack, or Telegram and send thoughtful, verified emails from your real Gmail with 1-tap approval.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html
      lang="en"
      className={`${inter.variable} ${instrumentSerif.variable} ${jetbrainsMono.variable}`}
    >
      <body className="min-h-screen bg-[var(--surface-paper)] text-[var(--ink-primary)] antialiased selection:bg-[var(--peach-highlight)] selection:text-[var(--ink-primary)]">
        <MotionProvider>{children}</MotionProvider>
      </body>
    </html>
  );
}
