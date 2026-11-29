import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Outreach Copilot — Voice-First Founder Outreach & Trust Front-Door",
  description:
    "Skip the ATS queue. Text your copilot in iMessage, Slack, or Telegram and send zero-slop cold emails from your real Gmail with 1-tap approval.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-white text-[#0b0b0c] antialiased selection:bg-[#ffd0c4] selection:text-[#0b0b0c]">
        {children}
      </body>
    </html>
  );
}
