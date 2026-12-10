import { type BundledLocale, isBundledLocale } from '@/i18n'

type Row = readonly [title: string, description: string]

/**
 * FORK: copy for the New-tab-target row (Settings › Appearance › Window
 * Layout, id `appearance.new-tab-target`). The row edits
 * `display.new_tab_target` in config.yaml: "agent" (the default) makes the
 * new-tab shortcut always start a Hermes-agent session; "workspace" restores
 * Bot Mode's contextual aim at the selected bot. Not in the shared i18n
 * catalog because it is a fork-local row — same pattern as
 * `appearance-advanced-copy.ts`.
 */
const COPY: Record<BundledLocale, Row> = {
  en: [
    'New tab opens a Hermes-agent session',
    'The new-tab shortcut (⌘T / Ctrl+T) always starts a session in the Hermes agent, never a chat with the bot Bot Mode has selected. Turn off to follow the selected bot.'
  ],
  fr: [
    'Nouvel onglet : session de l’agent Hermes',
    'Le raccourci nouvel onglet (⌘T / Ctrl+T) démarre toujours une session dans l’agent Hermes, jamais une discussion avec le bot sélectionné en mode Bot. Désactivez pour suivre le bot sélectionné.'
  ],
  de: [
    'Neuer Tab öffnet eine Hermes-Agent-Sitzung',
    'Die Tastenkombination für neue Tabs (⌘T / Strg+T) startet immer eine Sitzung im Hermes-Agent, nie einen Chat mit dem im Bot-Modus gewählten Bot. Ausschalten, um dem gewählten Bot zu folgen.'
  ],
  es: [
    'Nueva pestaña: sesión del agente Hermes',
    'El atajo de nueva pestaña (⌘T / Ctrl+T) siempre inicia una sesión en el agente Hermes, nunca un chat con el bot seleccionado en el modo Bot. Desactívalo para seguir al bot seleccionado.'
  ],
  ja: [
    '新しいタブで Hermes エージェントのセッションを開く',
    '新規タブのショートカット（⌘T / Ctrl+T）は常に Hermes エージェントのセッションを開始し、ボットモードで選択中のボットとのチャットは開きません。オフにすると選択中のボットに従います。'
  ],
  zh: [
    '新标签页打开 Hermes 智能体会话',
    '新建标签页快捷键（⌘T / Ctrl+T）始终启动 Hermes 智能体会话，而不是与机器人模式中所选机器人的聊天。关闭后可跟随所选机器人。'
  ],
  'zh-hant': [
    '新增分頁開啟 Hermes 代理工作階段',
    '新增分頁快速鍵（⌘T / Ctrl+T）一律啟動 Hermes 代理工作階段，而非與機器人模式所選機器人的對話。關閉後改為跟隨所選機器人。'
  ],
  ru: [
    'Новая вкладка: сеанс агента Hermes',
    'Сочетание новой вкладки (⌘T / Ctrl+T) всегда запускает сеанс агента Hermes, а не чат с ботом, выбранным в режиме ботов. Отключите, чтобы следовать за выбранным ботом.'
  ],
  ar: [
    'التبويب الجديد يفتح جلسة وكيل Hermes',
    'اختصار التبويب الجديد (⌘T / Ctrl+T) يبدأ دائمًا جلسة في وكيل Hermes، وليس محادثة مع الروبوت المحدد في وضع الروبوتات. أوقفه لاتباع الروبوت المحدد.'
  ]
}

export function newTabTargetCopy(locale: string): Row {
  return COPY[isBundledLocale(locale) ? locale : 'en']
}
