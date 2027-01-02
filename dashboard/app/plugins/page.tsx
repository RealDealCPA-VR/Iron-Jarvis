"use client";

import { PageShell, Reveal } from "@/components/motion";
import { PageHeader } from "@/components/PageHeader";
import { PluginsList } from "@/components/plugins/PluginsList";
import { PluginRuntimesCard } from "@/components/plugins/PluginRuntimesCard";
import { PLUGINS_LABEL, PLUGINS_SUBTITLE } from "@/lib/pluginWords";

/**
 * Plug-ins (plug-in plan P1a, docs/PACKS-PLAN-2026-12-19.md): the left
 * pane's fourth row, directly under Everything. Everything the user added
 * from outside Iron Jarvis, each with the on/off switch its kind already has
 * (components/plugins/PluginsList holds the list and its rules).
 */
export default function PluginsPage() {
  return (
    <PageShell>
      <Reveal>
        <PageHeader title={PLUGINS_LABEL} subtitle={PLUGINS_SUBTITLE} />
      </Reveal>
      <Reveal>
        <PluginsList />
      </Reveal>
      <Reveal>
        <PluginRuntimesCard />
      </Reveal>
    </PageShell>
  );
}
