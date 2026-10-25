import { HoneyEmberBackground } from "@/components/ui/honey-ember-background";

export default function HoneyEmberBackgroundDemo() {
  return (
    <HoneyEmberBackground variant="dark" className="min-h-screen w-full flex items-center justify-center p-8">
      <div className="text-center space-y-2">
        <h1 className="text-4xl font-semibold tracking-tight text-white">LDRP AI</h1>
        <p className="text-sm text-sky-200">Dark Blue, Lighter Blue &amp; Pink Ambient Glow Theme</p>
      </div>
    </HoneyEmberBackground>
  );
}
