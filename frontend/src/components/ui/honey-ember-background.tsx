import { forwardRef, type HTMLAttributes, type ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface HoneyEmberBackgroundProps extends HTMLAttributes<HTMLDivElement> {
  children?: ReactNode;
  variant?: "dark" | "light";
}

const HoneyEmberBackground = forwardRef<
  HTMLDivElement,
  HoneyEmberBackgroundProps
>(({ children, className, variant = "dark", ...props }, ref) => {
  return (
    <div
      ref={ref}
      data-slot="honey-ember-background"
      className={cn(
        "relative isolate overflow-hidden",
        variant === "dark" ? "bg-[#070A1A] text-[#F8FAFC]" : "bg-[#F8FAFF] text-[#090E26]",
        className
      )}
      {...props}
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -inset-6 -z-10 blur-xl"
      >
        <div className={cn("absolute inset-0", variant === "dark" ? "bg-[#070A1A]" : "bg-[#F8FAFF]")} />

        {/* Dark Blue Orb */}
        <div className="absolute -top-[14%] -left-[6%] h-[70%] w-[70%] rounded-full bg-[#172AFF] opacity-75 blur-3xl" />

        {/* Lighter Blue Orb */}
        <div className="absolute top-[8%] right-[-8%] h-[62%] w-[62%] rounded-full bg-[#38BDF8] opacity-70 blur-3xl" />

        {/* Deep Royal Blue Orb */}
        <div className="absolute bottom-[-22%] left-[12%] h-[66%] w-[66%] rounded-full bg-[#2563EB] opacity-60 blur-3xl" />

        {/* Pink Theme Orb - Kept As It Is */}
        <div className="absolute right-[20%] bottom-[-10%] h-[56%] w-[56%] rounded-full bg-[#FECACA] opacity-68 blur-3xl" />
      </div>

      <div
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute inset-0 -z-10 [background-size:4px_4px]",
          variant === "dark"
            ? "[background-image:radial-gradient(circle_at_center,#60A5FA_1px,transparent_1px)] opacity-[0.045]"
            : "[background-image:radial-gradient(circle_at_center,#1E3A8A_1px,transparent_1px)] opacity-[0.035]"
        )}
      />

      {children}
    </div>
  );
});

HoneyEmberBackground.displayName = "HoneyEmberBackground";

export default HoneyEmberBackground;
export { HoneyEmberBackground };
