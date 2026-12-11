import ReactMarkdown, { type Components } from "react-markdown";

import { ExternalLink } from "./ui";

// Each Markdown element gets its Tailwind styling here. Raw HTML inside the
// Markdown is dropped (skipHtml), so a report can never inject markup.
const components: Components = {
  h1: ({ children }) => (
    <h1 className="mb-6 text-3xl font-semibold tracking-tight text-slate-900 dark:text-white">
      {children}
    </h1>
  ),
  h2: ({ children }) => (
    <h2 className="mt-10 mb-4 border-b border-slate-200 pb-2 text-xl font-semibold text-slate-900 dark:border-slate-800 dark:text-white">
      {children}
    </h2>
  ),
  h3: ({ children }) => (
    <h3 className="mt-6 mb-2 text-lg font-semibold text-slate-900 dark:text-white">{children}</h3>
  ),
  p: ({ children }) => <p className="my-3 leading-7 text-slate-700 dark:text-slate-300">{children}</p>,
  ul: ({ children }) => <ul className="my-3 space-y-3 pl-5 list-disc marker:text-slate-400">{children}</ul>,
  ol: ({ children }) => <ol className="my-3 space-y-3 pl-5 list-decimal marker:text-slate-400">{children}</ol>,
  li: ({ children }) => <li className="pl-1 leading-7 text-slate-700 dark:text-slate-300">{children}</li>,
  blockquote: ({ children }) => (
    <blockquote className="my-4 border-l-4 border-indigo-300 bg-indigo-50/50 py-1 pr-3 pl-4 font-serif text-slate-800 italic dark:border-indigo-500/50 dark:bg-indigo-500/5 dark:text-slate-200">
      {children}
    </blockquote>
  ),
  a: ({ href, children }) => <ExternalLink href={href ?? "#"}>{children}</ExternalLink>,
  strong: ({ children }) => <strong className="font-semibold text-slate-900 dark:text-white">{children}</strong>,
  code: ({ children }) => (
    <code className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[0.85em] text-slate-700 dark:bg-slate-800 dark:text-slate-300">
      {children}
    </code>
  ),
  hr: () => <hr className="my-8 border-slate-200 dark:border-slate-800" />,
};

export function Markdown({ text }: { text: string }) {
  return (
    <ReactMarkdown components={components} skipHtml>
      {text}
    </ReactMarkdown>
  );
}
