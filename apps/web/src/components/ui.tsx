import type { ButtonHTMLAttributes, ReactNode } from "react";

const VARIANTS = {
  plain: "border border-line bg-surface hover:bg-inset",
  primary: "bg-accent text-on-accent hover:opacity-90",
  danger: "border border-bad text-bad hover:bg-bad hover:text-surface",
  emergency: "bg-bad text-surface hover:opacity-90",
};

export function Button({
  variant = "plain", className = "", ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: keyof typeof VARIANTS }) {
  return (
    <button
      type="button"
      className={`inline-flex min-h-9 items-center justify-center gap-2 rounded-md px-3 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${VARIANTS[variant]} ${className}`}
      {...rest}
    />
  );
}

export function Panel({
  title, aside, children, className = "",
}: { title: string; aside?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section aria-label={title} className={`flex min-h-0 flex-col bg-surface ${className}`}>
      <header className="flex min-h-10 items-center justify-between gap-3 px-4 pt-2">
        <h2 className="text-sm font-semibold">{title}</h2>
        {aside}
      </header>
      {children}
    </section>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="px-4 py-3 text-sm text-muted">{children}</p>;
}

export const inputClass =
  "min-h-9 w-full rounded-md border border-line bg-inset px-3 text-sm placeholder:text-muted disabled:opacity-50";
