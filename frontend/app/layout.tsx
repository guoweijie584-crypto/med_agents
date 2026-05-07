import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "血糖多智能体咨询",
  description: "患者端血糖咨询与管理工作台"
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
