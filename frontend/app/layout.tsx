import type { Metadata } from 'next'
import './globals.css'

export const metadata: Metadata = {
  title: 'Pagewise — study with your notes',
  description: 'Your notes, a little more understood.',
}

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>
}
