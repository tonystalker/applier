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

const siteUrl = (process.env.NEXT_PUBLIC_SITE_URL || "http://localhost:3001").trim();

export const metadata: Metadata = {
  metadataBase: new URL(siteUrl),
  title: {
    default: "GTM Outreach Copilot | Signal-Driven Product Marketing That Gets Replies",
    template: "%s | GTM Outreach Copilot",
  },
  description:
    "Spot launch, funding, and hiring intent signals. Text your copilot in Slack, iMessage, or Telegram and send verified B2B buyer emails from your real Gmail with 1-tap approval.",
  openGraph: {
    title: "GTM Outreach Copilot | Signal-Driven Product Marketing That Gets Replies",
    description:
      "Signal-triggered B2B outreach from your own Gmail with 1-tap approval, A/B playbook analytics, and warm-up guardrails.",
    type: "website",
  },
  twitter: {
    card: "summary_large_image",
    title: "GTM Outreach Copilot",
    description:
      "Signal-triggered GTM outreach for product marketers and founders with 1-tap approval.",
  },
  robots: {
    index: true,
    follow: true,
  },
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
