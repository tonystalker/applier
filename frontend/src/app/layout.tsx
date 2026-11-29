import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Outreach Copilot — Voice-First Autonomous Outreach",
  description:
    "Trust-first Gmail outreach copilot for Job Hunt & Product Marketing with HITL approvals and iMessage/Slack/Telegram integration.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}
