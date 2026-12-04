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

const siteUrl = (process.env.NEXT_PUBLIC_SITE_URL || "http://localhost:3000").trim();

export const metadata: Metadata = {
  metadataBase: new URL(siteUrl),
  title: {
    default: "Job Outreach Copilot | Voice-First Founder Outreach That Gets Replies",
    template: "%s | Job Outreach Copilot",
  },
  description:
    "Skip the ATS queue. Text your copilot in iMessage, Slack, or Telegram and send thoughtful, verified founder emails from your real Gmail with 1-tap approval.",
  openGraph: {
    title: "Job Outreach Copilot | Voice-First Founder Outreach That Gets Replies",
    description:
      "Skip the ATS queue. Send human-approved, verified founder emails from your own Gmail with built-in warm-up guardrails.",
    type: "website",
  },
  twitter: {
    card: "summary_large_image",
    title: "Job Outreach Copilot",
    description:
      "Voice-first founder outreach for job seekers with 1-tap approval and Gmail warm-up guardrails.",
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
