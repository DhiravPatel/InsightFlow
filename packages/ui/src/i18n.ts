/**
 * UI-03: every visible string is a message the host can override (`messages` prop / property).
 * Built-in catalogues: English and Hindi. `{name}` placeholders are filled by `format()`.
 * Server-produced text (answers, narratives, limitations) arrives already in the user's
 * language from the narrative layer and is never re-translated here.
 */

export interface Messages {
  label: string;
  placeholder: string;
  ask: string;
  suggestions: string;
  suggestionKindKpi: string;
  suggestionKindVerified: string;
  working: string;
  certified: string;
  uncertified: string;
  confidence: string;
  bandHigh: string;
  bandMedium: string;
  bandLow: string;
  answerRegion: string;
  showTable: string;
  showChart: string;
  chartFallback: string;
  howCalculated: string;
  howTitle: string;
  howSteps: string;
  howDefinitions: string;
  howSql: string;
  howUnavailable: string;
  close: string;
  details: string;
  assumptions: string;
  limitations: string;
  followUps: string;
  sources: string;
  sourceSection: string;
  sourceEffective: string;
  clarify: string;
  drivers: string;
  driverMember: string;
  driverBefore: string;
  driverAfter: string;
  driverChange: string;
  driverShare: string;
  helpful: string;
  notHelpful: string;
  feedbackThanks: string;
  feedbackReason: string;
  feedbackComment: string;
  feedbackSend: string;
  reason_wrong_number: string;
  reason_wrong_metric: string;
  reason_wrong_scope: string;
  reason_wrong_period: string;
  reason_unclear: string;
  reason_slow: string;
  reason_other: string;
  errorGeneric: string;
  errorSignIn: string;
  errorBusy: string;
  rowsTruncated: string;
  exportData: string;
  exportDone: string;
  exportDenied: string;
}

export const en: Messages = {
  label: "Ask a question about your business",
  placeholder: "e.g. net sales last month",
  ask: "Ask",
  suggestions: "Suggestions",
  suggestionKindKpi: "Key metric",
  suggestionKindVerified: "Verified question",
  working: "Working on it…",
  certified: "Certified",
  uncertified: "Uncertified",
  confidence: "Confidence: {band}",
  bandHigh: "high",
  bandMedium: "medium",
  bandLow: "low",
  answerRegion: "Answer",
  showTable: "Show table",
  showChart: "Show chart",
  chartFallback: "The chart could not be drawn; the table shows the same data.",
  howCalculated: "How was this calculated?",
  howTitle: "How this answer was calculated",
  howSteps: "Steps",
  howDefinitions: "Metric definitions",
  howSql: "SQL",
  howUnavailable: "The calculation details for this answer are no longer available.",
  close: "Close",
  details: "Details",
  assumptions: "Assumptions",
  limitations: "Limitations",
  followUps: "Related questions",
  sources: "Sources",
  sourceSection: "Section",
  sourceEffective: "effective {date}",
  clarify: "Which one did you mean?",
  drivers: "What changed",
  driverMember: "Member",
  driverBefore: "Before",
  driverAfter: "After",
  driverChange: "Change",
  driverShare: "Share of change",
  helpful: "Helpful",
  notHelpful: "Not helpful",
  feedbackThanks: "Thanks, your feedback was recorded.",
  feedbackReason: "What was wrong?",
  feedbackComment: "Comment (optional)",
  feedbackSend: "Send feedback",
  reason_wrong_number: "A number is wrong",
  reason_wrong_metric: "Wrong metric",
  reason_wrong_scope: "Wrong stores, teams or region",
  reason_wrong_period: "Wrong time period",
  reason_unclear: "Hard to understand",
  reason_slow: "Too slow",
  reason_other: "Something else",
  errorGeneric: "Something went wrong. Please try again.",
  errorSignIn: "Please sign in to ask questions.",
  errorBusy: "The system is busy. Please try again in a moment.",
  rowsTruncated: "Showing the first {shown} of {total} rows.",
  exportData: "Export CSV",
  exportDone: "The export was downloaded. It is watermarked with your name.",
  exportDenied: "You are not allowed to export this data.",
};

export const hi: Messages = {
  label: "अपने व्यवसाय के बारे में प्रश्न पूछें",
  placeholder: "जैसे: पिछले महीने की नेट बिक्री",
  ask: "पूछें",
  suggestions: "सुझाव",
  suggestionKindKpi: "मुख्य मीट्रिक",
  suggestionKindVerified: "सत्यापित प्रश्न",
  working: "उत्तर तैयार हो रहा है…",
  certified: "प्रमाणित",
  uncertified: "अप्रमाणित",
  confidence: "विश्वास स्तर: {band}",
  bandHigh: "उच्च",
  bandMedium: "मध्यम",
  bandLow: "निम्न",
  answerRegion: "उत्तर",
  showTable: "तालिका दिखाएँ",
  showChart: "चार्ट दिखाएँ",
  chartFallback: "चार्ट नहीं बन सका; तालिका में वही डेटा है।",
  howCalculated: "यह कैसे निकाला गया?",
  howTitle: "यह उत्तर कैसे निकाला गया",
  howSteps: "चरण",
  howDefinitions: "मीट्रिक की परिभाषाएँ",
  howSql: "SQL",
  howUnavailable: "इस उत्तर की गणना का विवरण अब उपलब्ध नहीं है।",
  close: "बंद करें",
  details: "विवरण",
  assumptions: "मान्यताएँ",
  limitations: "सीमाएँ",
  followUps: "संबंधित प्रश्न",
  sources: "स्रोत",
  sourceSection: "खंड",
  sourceEffective: "{date} से लागू",
  clarify: "आपका मतलब किससे था?",
  drivers: "क्या बदला",
  driverMember: "सदस्य",
  driverBefore: "पहले",
  driverAfter: "बाद में",
  driverChange: "बदलाव",
  driverShare: "बदलाव में हिस्सा",
  helpful: "उपयोगी",
  notHelpful: "उपयोगी नहीं",
  feedbackThanks: "धन्यवाद, आपकी प्रतिक्रिया दर्ज हो गई।",
  feedbackReason: "क्या गलत था?",
  feedbackComment: "टिप्पणी (वैकल्पिक)",
  feedbackSend: "प्रतिक्रिया भेजें",
  reason_wrong_number: "कोई संख्या गलत है",
  reason_wrong_metric: "गलत मीट्रिक",
  reason_wrong_scope: "गलत स्टोर, टीम या क्षेत्र",
  reason_wrong_period: "गलत समय अवधि",
  reason_unclear: "समझने में कठिन",
  reason_slow: "बहुत धीमा",
  reason_other: "कुछ और",
  errorGeneric: "कुछ गलत हो गया। कृपया फिर से प्रयास करें।",
  errorSignIn: "प्रश्न पूछने के लिए कृपया साइन इन करें।",
  errorBusy: "सिस्टम व्यस्त है। कृपया थोड़ी देर बाद प्रयास करें।",
  rowsTruncated: "{total} में से पहली {shown} पंक्तियाँ दिखाई जा रही हैं।",
  exportData: "CSV निर्यात करें",
  exportDone: "निर्यात डाउनलोड हो गया। इस पर आपका नाम अंकित है।",
  exportDenied: "आपको यह डेटा निर्यात करने की अनुमति नहीं है।",
};

export const catalogues: Readonly<Record<string, Messages>> = { en, hi };

/** Pick the built-in catalogue for a BCP 47 locale ("hi-IN" -> hi), English otherwise. */
export function messagesFor(locale: string | undefined, overrides?: Partial<Messages>): Messages {
  const lang = (locale ?? "en").toLowerCase().split("-")[0] ?? "en";
  return { ...(catalogues[lang] ?? en), ...(overrides ?? {}) };
}

export function format(template: string, values: Readonly<Record<string, string | number>>): string {
  return template.replace(/\{(\w+)\}/g, (m, k: string) => (k in values ? String(values[k]) : m));
}
