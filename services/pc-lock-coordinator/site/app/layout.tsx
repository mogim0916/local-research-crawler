import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "크롤러 컴퓨터 실행 조정",
  description: "로컬 연구 크롤러의 비공개 컴퓨터 실행 조정 서비스",
  icons: {
    icon: "/favicon.svg",
    shortcut: "/favicon.svg",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="ko">
      <body className="antialiased">{children}</body>
    </html>
  );
}
