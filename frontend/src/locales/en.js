// English locale (I18N-1: copy externalized so a second locale can be added).
export default {
  app: {
    title: 'Parlamonitor',
    tagline: 'Find out what happens in Parliament',
    skipToContent: 'Skip to content',
    loading: 'Loading…',
    error: 'Something went wrong while loading data.',
    retry: 'Try again',
    notFound: 'The page you are looking for was not found.',
    backHome: 'Back to home',
    source: 'Source',
    sourceNote: 'Data is sourced from parlament.hu; processing by Parlamonitor.',
    openData: 'Open data',
    terms: 'Terms of use',
    dataTerms: 'Terms of use for parlament.hu data',
    pager: {
      nav: 'Pagination',
      prev: 'Previous page',
      next: 'Next page',
      status: 'Page {page} of {total}',
    },
  },
  // `representatives` is the merged Felszólalók page: representatives, nationality
  // advocates and the other speakers in one list, picked apart by category chips
  // (REP-1). `advocates` / `speakers` name two of those chips.
  nav: { home: 'Home', menu: 'Main menu', submenu: 'submenu', search: 'Search', sessions: 'Sittings', sessionsPlenary: 'Plenary sitting days', sessionsCommittees: 'Committee sittings', representatives: 'Speakers', advocates: 'Nationality advocates', speakers: 'Other speakers', officials: 'Office holders', portfolios: 'Portfolios', committees: 'Committees', factions: 'Factions', bills: 'Bills', documents: 'All documents', questions: 'Questions', votes: 'Votes', analyses: 'Analyses', analysesIndex: 'Overview', cohesion: 'Faction analysis', splits: 'Governing side divided', topics: 'Topics', interjections: 'Interjections', settlements: 'Settlements', settlementReps: 'Own constituency', about: 'About' },
  share: {
    label: 'Share', menu: 'Share options', native: 'Share…',
    facebook: 'Facebook', x: 'X', bluesky: 'Bluesky',
    copy: 'Copy link', copied: 'Copied to clipboard!',
  },
  embed: {
    label: 'Embed',
    title: 'Embed this figure',
    cycleNote: 'The embed code shows data for {cycle}.',
    scopeNote: 'The embed code shows data for {scope}.',
    copy: 'Copy code',
    copied: 'Copied!',
    preview: 'Preview ↗',
    openInteractive: 'Interactive version ↗',
    noData: 'No data to display.',
  },
  cycle: { label: 'Cycle', all: 'All cycles', count: '{n} cycles',
           multiHint: 'You can select several cycles.',
           scope: '{cycle} data', scopeAll: 'All-cycles data' },
  home: {
    // Screen readers only: the scope dropdown beside the box says what it searches.
    searchLabel: 'Search term',
    searchPlaceholder: 'e.g. housing, Paks, budget…',
    searchButton: 'Search',
    since: 'Since {year}:',
    countsLabel: 'What the database holds',
    stats: { sessions: 'sittings', speeches: 'speeches', sentences: 'sentences', representatives: 'representatives' },
    examplesTitle: 'Example search',
    examplesEmpty: 'No matches in this cycle.',
    rotation: { pause: 'Pause rotation', play: 'Resume rotation', prev: 'Previous', next: 'Next' },
    facts: {
      title: 'A number from Parliament',
      empty: 'Nothing to highlight for this cycle yet.',
      hoursMinutes: '{h} h {m} min',
      hours: '{h} h',
      minutes: '{m} min',
      speakingTime: {
        name: 'Speaking time',
        text: 'is how long {name} has spoken, longer than any other MP.',
        link: 'Speaking-time ranking',
      },
      interjections: {
        name: 'Interjections',
        text: "times {name} interjected during other members' speeches, more than anyone else.",
        link: 'Interjection network',
      },
      blindSpots: {
        name: 'Blind spots',
        text: 'Hungarian settlements were never named on the floor: {pct} of all {total}.',
        link: 'Map of the unmentioned places',
      },
      topTopic: {
        name: 'Top topic',
        text: 'of the policy content of speeches went to the most discussed topic: {topic}.',
        link: 'Topic analysis',
      },
      factionShare: {
        name: 'Factions',
        text: 'of all speaking time went to the faction that spoke the most: {faction}.',
        link: 'Speaking time by faction',
      },
      questions: {
        name: 'Questions',
        text: 'questions and interpellations were answered by the most-questioned ministry: {portfolio}.',
        link: 'Ministries',
      },
    },
    figures: {
      title: 'Figures from Parliament',
      empty: 'No figure to show for this cycle yet.',
      map: { title: 'Which places come up?', link: 'Full map' },
      interjections: {
        title: 'Who interrupts whom?',
        summary: 'The {n} members most involved · {total} interjections in all',
        link: 'Full network',
      },
      topics: {
        title: 'What does the House talk about?',
        summary: 'The {n} most discussed topics (of {total})',
        link: 'All topics',
      },
      speakers: {
        title: 'Who speaks the most?',
        legend: 'Factions',
        link: 'Speaking-time ranking',
      },
    },
  },
  // "A múlt héten" — the home page's digest of the sitting week just gone.
  lastWeek: {
    title: 'Last week',
    titleEarlier: 'The latest sitting days',
    allSittings: 'All sittings',
    stats: { days: 'sitting days', speeches: 'speeches', time: 'in session', votes: 'votes, {adopted} adopted' },
    waiting: 'Not processed yet',
    waitingNote: 'The sitting has been held or announced, but parlament.hu has not published its recording and transcript yet. They are added automatically as soon as they appear.',
    someWaiting: 'One sitting day is still waiting to be processed; the totals cover only the days already published. | {n} sitting days are still waiting to be processed; the totals cover only the days already published.',
    allWaiting: "The sitting day's recording and transcript have not appeared on parlament.hu yet; they will be summarised here once they arrive. | The sitting days' recordings and transcripts have not appeared on parlament.hu yet; they will be summarised here once they arrive.",
    somePartial: 'One sitting day is only partly processed: missing transcripts and video clips are still arriving. | Some sitting days are only partly processed: missing transcripts and video clips are still arriving.',
    topSpeakers: 'Spoke the most',
    words: 'Words of the week',
    wordTitle: "{n} occurrences — search the week's speeches",
    decisions: 'Decisions',
    categories: {
      law: 'Laws',
      resolution: 'Resolutions',
      personnel: 'Elections and appointments',
      immunity: 'Immunity cases',
      discipline: 'Disciplinary cases',
      interpellation: 'Interpellations',
    },
    outcome: {
      plain: { adopted: 'adopted', rejected: 'rejected' },
      agenda: { adopted: 'taken onto the agenda', rejected: 'not taken onto the agenda' },
      immunity: { adopted: 'immunity waived', rejected: 'immunity upheld' },
      discipline: { adopted: 'upheld', rejected: 'not upheld' },
      interpellation: { adopted: 'answer accepted', rejected: 'answer rejected' },
      mixed: '{votes} votes: {adopted} adopted, {rejected} rejected',
    },
    tallyTitle: '{yes} yes, {no} no, {abstain} abstained',
    moreDecisions: '+ {n} more',
    fewerDecisions: 'Fewer',
    interpNote: 'The House votes on an interpellation answer only when the MP who asked rejected it.',
    splits: 'Votes against the faction line',
    splitDefectors: "1 MP voted against their faction's position: | {n} MPs voted against their faction's position:",
    allSplits: "The week's votes by cross-voting",
    thisWeek: 'This week',
  },
  search: {
    title: 'Search the proceedings', placeholder: 'Term or "exact phrase"…', button: 'Search',
    results: 'results', resultsCapped: 'more than {n} results', noResults: 'No results for these filters.',
    tooSlow: 'The search matched too much of the corpus and was stopped. Try a longer or more specific term, or narrow the cycle or date range.',
    hint: 'Tip: use quotes for an exact phrase, e.g. "tisztelt ház".',
    filters: 'Filters', clearFilters: 'Clear filters', period: 'Term', dateFrom: 'From', dateTo: 'To',
    speaker: 'Speaker', faction: 'Faction', agendaType: 'Agenda type', all: 'All', watch: 'Watch', on: '·',
    // The policy topic (CAP) of a speech or a document.
    topic: 'Topic',
    // The speaker filter (SEA-3) and the suggestions that feed it (SEA-7).
    speakerPlaceholder: 'Name…',
    speakerHint: 'Start typing a name.',
    speakerNoMatch: 'No speaker by that name.',
    speakerClear: 'Clear the speaker filter',
    speakerSpeeches: '{n} speeches',
    speakerSuggest: 'Filter to a speaker:',
    // With no term and only a speaker filter, the results are their speeches.
    trendCaptionSpeaker: '{name}: speeches over time',
    // With no term and a topic filter (and perhaps a speaker).
    trendCaptionTopic: 'Speeches on {topics} over time',
    trendCaptionSpeakerTopic: '{name}: speeches on {topics} over time',
    // Multi-value filter (MultiSelect): the trigger's label and the panel's hint.
    selectedCount: '{n} selected', multiHint: 'You can pick several values.',
    sort: 'Sort:', sortRelevance: 'Relevance', sortNewest: 'Newest first', sortOldest: 'Oldest first',
    trendCaption: 'Occurrences of “{q}” over time',
    trendHint: 'Click a bar to narrow the search to that period.',
    breakdown: 'Breakdown of matches',
    breakdownFactions: 'Matches for “{q}” by faction',
    breakdownSpeakers: 'Matches for “{q}” by representative',
    cycleScope: 'Search is limited to speeches from {cycle}.',
    cycleScopeAll: 'switch to all cycles',
    // What the search box searches in (SEA-14): one scope or several, every one
    // of them searched on this page.
    scope: 'Search in',
    scopeAll: 'Everywhere',
    scopes: {
      plenary: 'Plenary sittings',
      committee: 'Committee meetings',
      documents: 'Documents',
      votes: 'Votes',
      people: 'People',
    },
    // The page title once the scopes go beyond the speeches, and the cycle note.
    titleAny: 'Search',
    cycleScopeAny: 'Search is limited to {cycle}.',
    // A search across several scopes: the summary line and each section's way
    // to all of its results.
    byScope: 'Results by scope',
    showAll: 'All results ({n})',
    // What a scope's results must be read with.
    notApplied: 'Not applied here: {filters}.',
    filterNames: {
      dates: 'date range', speaker: 'speaker', faction: 'faction', agenda: 'agenda type',
      topic: 'topic',
    },
    asSponsor: 'Only documents submitted by {name}.',
    asVoter: 'Roll-call votes, with how {name} voted.',
    peopleNeedTerm: 'Type a name to search for people.',
    // Where a topic alone is not a search (committee meetings, votes).
    needsTerm: 'Type a term or pick a speaker to search here.',
    // A record scope's own list page, for the filters this page does not carry.
    moreFilters: 'More filters and orderings on the {page} page →',
    listPages: { documents: 'Documents', votes: 'Votes', people: 'Speakers' },
    openMinutes: 'Open in the minutes',
    committeeUnavailable: 'Committee minutes cannot be searched on this server yet.',
  },
  viewer: {
    transcript: 'Transcript', noTranscript: 'No transcript text is available for this speech.',
    videoOnly: 'Video only.', play: 'Play from here', prevSpeech: 'Previous speech', nextSpeech: 'Next speech',
    playBtn: 'Play', pauseBtn: 'Pause', mute: 'Mute', unmute: 'Unmute',
    fullscreen: 'Fullscreen', seek: 'Seek within speech', volume: 'Volume',
    estimatedTiming: 'Estimated timing',
    estimatedTimingTip: 'Video timing is a positional estimate (by character position), so it is approximate.',
    viewOnParlament: 'View original on parlament.hu', license: 'License', agenda: 'Agenda item', speaker: 'Speaker',
    copyLink: 'Copy link', linkCopied: 'Link copied to clipboard', sittingDay: 'sitting', backToSession: 'Back to sitting',
    speechType: 'Speech type',
    autoplayNext: 'Autoplay next speech',
    autoplayNextTip: 'When this speech ends, move on to the next one and keep playing.',
  },
  // Speech annotation: readability (LIX) and lexical diversity (MATTR). The chip
  // shows only where a speech sits against the House's median — the raw scores are
  // uninterpretable on their own (the classic Swedish LIX labels are calibrated for
  // a long-word threshold of 6 and mean nothing at the Hungarian threshold of 8,
  // and MATTR is a bare ratio), so the number, its corpus quintile and the counts
  // behind it live in the tooltip instead. `*VsShort` is the dense sitting-day list.
  metrics: {
    lixName: 'Readability (LIX)',
    lixVs: {
      easier: 'easier to read',
      typical: 'typical',
      harder: 'harder to read',
    },
    lixVsShort: { easier: 'easier', typical: 'typical', harder: 'harder' },
    vsTip: 'Compared with the median of every measured speech in the House — the '
      + 'middle fifth counts as typical.',
    lixTip: 'Measured from the share of long words and the sentence length.',
    lixScore: 'LIX {value} — {band} of the House\'s speeches',
    lixCounts: '{words} words · {sentences} sentences · {perSentence} words/sentence · '
      + '{longShare}% long words (over 8 letters)',
    lixBand: {
      'very-easy': 'the easiest fifth',
      easy: 'the second-easiest fifth',
      average: 'the middle fifth',
      hard: 'the second-hardest fifth',
      'very-hard': 'the hardest fifth',
    },
    mattrName: 'Lexical diversity (MATTR)',
    mattrVs: {
      less: 'less varied vocabulary',
      typical: 'typical',
      more: 'more varied vocabulary',
    },
    mattrVsShort: { less: 'less varied', typical: 'typical', more: 'more varied' },
    mattrTip: 'What share of the word stems are distinct within any {window}-word '
      + 'window. Measured on lemmas, so Hungarian inflection does not masquerade as '
      + 'a richer vocabulary.',
    mattrScore: 'MATTR {value} — {band} of the House\'s speeches',
    mattrCounts: '{types} distinct stems · {tokens} words',
    mattrBand: {
      'very-low': 'the least varied fifth',
      low: 'the second-least-varied fifth',
      average: 'the middle fifth',
      high: 'the second-most-varied fifth',
      'very-high': 'the most varied fifth',
    },
  },
  // CAP policy topics (TOPIC-1..7). The chip says only the topic; everything that
  // qualifies it — how much of the speech it speaks for, what it won against, how
  // much stayed uncertain, and which model decided at which threshold — lives in
  // the panel that opens on click.
  // Strings of the two-series chart. Its own namespace because the page and the
  // embedded version (§4C) render the same component.
  topicMix: {
    speeches: 'Speeches',
    bills: 'Documents',
    // A fallback only: the caller names the reference line, because it is the
    // caller that knows what the bars are being read against.
    reference: 'Reference',
    tip: {
      speech: '{topic} — speeches: {pct} of the classified policy text '
        + '({words} words), the subject of {n} speeches.',
      bill: '{topic} — documents: {pct} of the classified policy text '
        + '({words} words), the subject of {n} documents.',
    },
  },
  topics: {
    chipTitle: 'Topic: {topic} — click for details',
    panelLabel: 'Topic of this speech',
    share: '{pct} of the classified text is about this ({n} passages).',
    alsoAbout: 'Also touched on',
    coverage: '{pct} of the speech could be classified confidently; the model '
      + 'makes no claim about the rest.',
    otherShare: '{pct} of the classified text is not policy content (greetings, '
      + 'points of order, personal remarks).',
    method: 'Classified automatically by the ParlaCAP model, paragraph by '
      + 'paragraph, at a {threshold}% confidence threshold. Indicative only, not '
      + 'an official categorisation.',
    // The same model over an iromány, but the text is a submitted document
    // rather than a speech, so the wording differs. Only the lines that change
    // live here; the rest fall back to the shared keys above.
    bill: {
      panelLabel: 'Topic of this document',
      coverage: '{pct} of the document could be classified confidently; the '
        + 'model makes no claim about the rest.',
      otherShare: '{pct} of the classified text is not policy content (cover '
        + 'sheet, registry stamps, signatures, procedural formulae).',
      method: 'Classified automatically by the ParlaCAP model from the text of '
        + 'the submitted document, block by block, at a {threshold}% confidence '
        + 'threshold. Indicative only, not an official categorisation.',
    },
    // The Témák analysis (TOPIC-9). Same namespace as the chip and the topic
    // names: a topic means the same thing in both places.
    page: {
      title: 'What is Parliament about?',
      lead: 'The agenda of the National Assembly by policy topic: what is talked '
        + 'about in the chamber, and what is submitted to it. The two are not the '
        + 'same list — the gap between them is itself a finding.',
      help1: 'Every speech, and the text of every readable document, is classified '
        + 'by a machine model into the 21 policy topics of the international CAP '
        + 'codebook, paragraph by paragraph, at a {threshold}% confidence '
        + 'threshold. Where the model is not confident enough, it says nothing.',
      help2: 'The bars show how the classified policy text divides up, weighted by '
        + 'words. Procedural, courtesy and personal passages ("other") are left '
        + 'out, and chairing speeches never reach the model at all.',
      unclassified: 'This deployment carries no topic classification.',
      coverageSpeech: '{pct} of speeches carry a topic ({n} of {total})',
      coverageBill: '{pct} of documents with readable text ({n} of {total})',
      sortBy: 'Sort by',
      chartCaption: 'How the classified text divides between policy topics',
      clickHint: 'Pick a topic to see who speaks about it, which faction, and how '
        + 'it has moved over the years.',
      close: 'Close',
      leadSpeech: '{pct} of the chamber’s classified policy text is about this, and '
        + 'it is the subject of {n} speeches.',
      leadNoSpeech: 'Nothing confidently classifiable was said about this topic in '
        + 'the selected period.',
      leadBill: 'Among documents it takes {pct}, and is the subject of {n} of them.',
      trendCaption: '{topic}: what share of the chamber’s text was about it each year',
      factions: 'Which faction talks about it',
      factionsNote: 'The bar is how much of a faction’s own classified policy '
        + 'speech goes here, so a small faction’s specialism is visible too. Below '
        + 'it: how much of everything said on the topic was theirs.',
      shareOfTopic: '{pct} of everything said on this topic',
      noFaction: 'No faction',
      speakers: 'Who talks about it',
      speakersNote: 'The speakers who spend most words on this topic, with their '
        + 'share of it.',
      noDetail: 'No breakdown for this topic in the selected period.',
      openBills: 'Documents on this topic',
      method: 'Classified automatically by the ParlaCAP model, paragraph by '
        + 'paragraph, at a {threshold}% confidence threshold. Indicative only, not '
        + 'an official categorisation.',
    },
    names: {
      Macroeconomics: 'Macroeconomics',
      'Civil Rights': 'Civil rights',
      Health: 'Health',
      Agriculture: 'Agriculture',
      Labor: 'Labour and employment',
      Education: 'Education',
      Environment: 'Environment',
      Energy: 'Energy',
      Immigration: 'Immigration',
      Transportation: 'Transport',
      'Law and Crime': 'Law and crime',
      'Social Welfare': 'Social welfare',
      Housing: 'Housing and development',
      'Domestic Commerce': 'Banking and domestic commerce',
      Defense: 'Defence',
      Technology: 'Science and technology',
      'Foreign Trade': 'Foreign trade',
      'International Affairs': 'Foreign affairs',
      'Government Operations': 'Government operations',
      'Public Lands': 'Public lands and water',
      Culture: 'Culture',
      Other: 'Other, non-policy',
    },
  },
  clipExport: {
    button: 'Download video',
    segmentButton: 'Download this sentence as a video clip',
    title: 'Download a video clip',
    close: 'Close',
    segment: 'Segment',
    from: 'From',
    to: 'To',
    length: 'Length',
    subtitles: 'Subtitles',
    subNone: 'No subtitles',
    subNoneHint: 'video only',
    subSoft: 'Soft subtitles',
    subSoftHint: 'fast, video not re-encoded',
    subBurn: 'Burned-in subtitles',
    subBurnHint: 'painted into the picture; for social video',
    wholeSpeech: 'Whole speech',
    keepOpen: 'Keep this window open until it finishes.',
    watermark: 'Parlamonitor watermark',
    watermarkHint: 'logo top-right, date top-left (re-encodes the video)',
    noTextNote: 'This speech has no transcript, so it can only be exported without subtitles.',
    reencodeWarn: 'This option (burned-in subtitles, watermark or portrait format) re-encodes the video, so the download can be markedly slower.',
    mobileWarn: 'You appear to be on a mobile device. In-browser video processing can be much slower here and uses a lot of memory — use a desktop computer if you can.',
    format: 'Format',
    orient_landscape: 'Landscape',
    orient_portrait: 'Portrait',
    orientHint_landscape: 'original',
    orientHint_portrait: 'TikTok / Reels',
    quality: 'Quality',
    quality_low: 'Low',
    quality_medium: 'Medium',
    quality_high: 'High',
    start: 'Start export',
    cancel: 'Cancel',
    cancelled: 'Export cancelled.',
    phaseLoading: 'Loading video engine…',
    phaseFetching: 'Downloading video…',
    phaseEncoding: 'Assembling file…',
    phaseEncodingBurn: 'Re-encoding video with subtitles…',
    ready: 'Your clip is ready.',
    download: 'Save MP4',
    saved: 'Saving started',
    savedNote: 'The download has started — look for the file among your browser’s downloads.',
    another: 'New clip',
    provenance: 'The file is produced in your browser from the public parlament.hu recording and the official transcript. Source: Hungarian National Assembly.',
    unsupported: 'Your browser does not support in-browser video export.',
    failed: 'Could not produce the clip. Please try again.',
  },
  entity: {
    uncertain: 'Uncertain match',
    profile: 'Profile',
    kmonitor: 'K-Monitor database',
    wikipedia: 'Wikipedia',
    timeMarker: 'Time in the proceedings',
  },
  sessions: {
    noCommitteeMeetings: 'No committee sitting recorded for this cycle.',
    onlyAvailable: 'Only with video, minutes or reports',
    noAvailableCommitteeMeetings: 'No committee sitting with a video, minutes or reports in this cycle.',
    speechesCount: '{count} contributions',
    minutesNotRead: 'Minutes (PDF)',
    committeeSitting: 'committee sitting',
    prevSitting: 'Previous sitting',
    nextSitting: 'Next sitting',
    sittingNav: 'Move to another sitting of this committee',
    title: 'Sittings', date: 'Date', sitting: 'Sitting', speeches: 'speeches', agendaItems: 'agenda items',
    open: 'Open', agenda: 'Agenda', duration: 'Duration',
    dayNav: 'Go to another sitting day', prevDay: 'Previous sitting', nextDay: 'Next sitting',
    wordcloud: 'What was discussed on this day?',
    wordcloudCaption: 'Words most characteristic of this day: frequent here but rare on the cycle\'s other sitting days (TF·IDF). Words are shown as their lemma (inflected forms merged) and recognized names (people, places, organisations) appear in italics. Chairing and common filler words excluded. Click a word to search that day.',
    wordcloudCount: 'occurrences',
    wordcloudEntity: 'name',
    topicsPreview: 'Topics of the day',
    topSpeakers: 'Who spoke the most on this day?',
    topSpeakersCaption: 'Representatives by total speaking time on this sitting day (chairing and procedural speeches excluded). Click a name to open the representative\'s profile.',
    newWords: 'Which words were said for the first time?',
    metricsLabel: 'Speech metrics',
    metricsShow: 'Speech metrics',
    metricsHide: 'Hide speech metrics',
    metricsCaption: 'Two comparisons per speech: how hard it is to read (LIX — the '
      + 'share of long words and the sentence length) and how varied its vocabulary '
      + 'is (MATTR — how distinct the word stems are). Each says only where the '
      + 'speech sits against the median of every speech in the House, since neither '
      + 'score means anything on an absolute scale; hover a chip for the number '
      + 'itself. Only substantive speeches of sufficient length are measured — '
      + 'chairing and short remarks carry no score. Hidden by default: switching '
      + 'it on here also annotates the individual speech pages, and is remembered '
      + 'on this device.',
    newWordsCaption: 'These lemmas were spoken in parliament for the first time on this sitting day — never before, previous cycles included (based on the transcripts available). Names and capitalized (proper-noun) words are excluded, as are forms the Hungarian spelling dictionary does not recognise as a dictionary form (mostly slips of the automatic lemmatizer), unless they were said in exactly that form that day. The number is how often it was said that day. Click a word to search that day.',
    newWordsAll: 'Show all {n} words',
    newWordsFewer: 'Show fewer',
    showTranscript: 'Show transcript',
    hideTranscript: 'Hide transcript',
    openViewer: 'Open video & transcript',
    // The day has a recording but is not cut into per-speech clips yet, so the
    // viewer opens the whole-day video rather than this speech — promise that,
    // not what `openViewer` promises.
    openDayVideo: 'Open the day\'s full recording',
    transcriptLoading: 'Loading transcript…',
    transcriptLoadError: 'Could not load the transcript.',
    upcoming: 'Upcoming',
    upcomingNote: 'This sitting is already on the Assembly\'s schedule — the recording and transcript will be available soon.',
    notProcessed: 'This sitting has not been processed yet.',
    notReady: 'Being processed',
    notReadyNote: 'The National Assembly has not fully published this sitting day yet: per-speech timings, video and transcript are not available. They will appear here automatically once released.',
    // Same state, but the whole-day recording is already published — the ▶ on each
    // speech opens it (there are no per-speech clips and no transcript yet).
    notReadyVideoNote: 'The National Assembly has not fully published this sitting day yet: per-speech timings and the transcript are not available. The day\'s full recording is already watchable, though — open it with the ▶ icon. The rest will appear here automatically once released.',
    // Browsable, but the Assembly publishes a day in instalments (the transcript
    // lands days after the recording, and per-speech video windows arrive in
    // batches), so mark a day that is not complete yet.
    partial: 'Partly processed',
    partialNote: 'The National Assembly has not published the transcript or the video clip of every speech of this sitting day yet. Whatever is missing is picked up automatically as it appears.',
    // The Assembly has not linked this day's speeches to agenda items yet, so the
    // day is shown as a single chronological list.
    unlistedAgenda: 'Speeches of the sitting day',
  },
  reps: {
    title: 'Speakers',
    // The switch at the top of the search card: the same question asked by name
    // (the list, REP-1) or by place ("Find your MP", REP-10). The place branch is
    // labelled with lookup.title, so the question is worded in one place only.
    searchMode: 'Search by',
    modeName: 'By name',
    // Category chips under the search box; representatives by default (REP-1).
    category: 'Category',
    role: {
      mp: 'Representatives',
      advocate: 'Nationality advocates',
      other: 'Other speakers',
      all: 'All',
    },
    allNote: 'Everyone with a part in the National Assembly, in one list: the '
      + 'representatives, the nationality advocates, and those who speak without '
      + 'a mandate — ministers, state secretaries, the President of the Republic '
      + 'and invited guests.',
    searchPlaceholder: 'Search representatives by name…', faction: 'Faction',
    constituency: 'Constituency', speeches: 'speeches', speakingTime: 'speaking time', sortName: 'By name',
    sortSpeeches: 'By speeches', sortSpeakingTime: 'By speaking time', noResults: 'No matching representatives.', profile: 'Profile',
    filterByFaction: 'Filter representatives of {faction}',
    // Terminated mandates (REP-14). A cycle lists everyone who held a mandate in it;
    // "active" is read against that cycle, not against today.
    mandateFilter: 'Mandate',
    mandateAll: 'All',
    mandateActive: 'Active',
    mandateTerminated: 'Terminated',
    mandateFilterNote: '"Active" is read against the selected cycle: in the running '
      + 'cycle it means still sitting, in a closed one that the mandate lasted to the '
      + 'end of the term.',
    mandateEnded: 'mandate terminated',
    // Nationality advocates (szószólók): they sit and speak without a mandate (REP-9).
    mandate: 'Mandate',
    advocateFor: '{nationality} nationality advocate',
    advocatesUnit: 'advocates',
    advocateNote: 'Each of Hungary\'s 13 recognised nationalities elects an advocate '
      + '(szószóló). Advocates take part in the work of the Assembly — they speak and '
      + 'submit documents — but they are not representatives: they have no faction, no '
      + 'constituency and no vote.',
    searchAdvocatePlaceholder: 'Search advocates by name…',
    noAdvocateResults: 'No matching advocates.',
    // Other speakers: they spoke in the House holding no mandate (REP-12).
    othersUnit: 'speakers',
    otherNote: 'Not only representatives speak in the National Assembly: so do '
      + 'ministers and state secretaries — who are often not MPs — the President '
      + 'of the Republic, the heads of independent bodies and invited guests. '
      + 'They are listed here: they have no faction, no constituency and no vote, '
      + 'and it is their office that identifies them.',
    searchOtherPlaceholder: 'Search speakers by name…',
    noOtherResults: 'No matching speakers.',
  },
  // Office holders (REP-11) — the Assembly's official registry back to 1990, one
  // row per term of office.
  officials: {
    title: 'Office holders',
    intro: 'Who held which government or parliamentary office, and from when to '
      + 'when — according to the National Assembly\'s official registry, from '
      + '1990 to today. One row is one term, so the same person can appear under '
      + 'several offices; the list also includes people who never spoke in the House.',
    unit: 'terms of office',
    searchPlaceholder: 'Search by name or office…',
    category: 'Type of office',
    status: 'Status',
    statusCurrent: 'Still in office',
    statusPast: 'Former',
    // A cycle shows the terms *held during* it, not only those that began in it —
    // so the label says which, rather than the generic "{cycle} data".
    scopeHeld: 'held during {cycle}',
    scopeStarted: 'began in {cycle}',
    startedHint: '{count} of them began in this cycle',
    startedShowAll: 'show all {count}',
    started: 'Start',
    startedAll: 'All',
    startedInCycle: 'Began in this cycle',
    inOffice: 'in office',
    isMp: 'representative',
    sortStart: 'By start date',
    sortOffice: 'By office',
    noResults: 'No matching terms of office.',
    // The registry's own categories (the portal's own filters).
    categories: {
      pm: 'Prime Minister',
      minister: 'Minister',
      'state-secretary': 'State secretary',
      parliamentary: 'Parliamentary office holder',
      senior: 'Other senior office',
      other: 'Other office',
      uncategorised: 'Uncategorised',
    },
  },
  // "Find your MP" — settlement → single-member constituency → MP (REP-10).
  // Portfolios (§6C): the government side of the record.
  committees: {
    noSpeakersNamed: 'These minutes name no speakers: the text is printed under each agenda point with nothing attributed.',
    words: '{count} words',
    topSpeakers: 'Who did most of the talking?',
    topSpeakersCaption: 'Speakers ranked by how much they said, measured as the '
      + 'length of the transcribed text. Committee minutes carry no timings at '
      + 'all, so — unlike a plenary sitting day — this cannot be speaking time. '
      + 'The chair is included: in committee they take part in the debate rather '
      + 'than only presiding.',
    title: 'Committees',
    intro: 'The committees of the National Assembly: who sits on them, when they '
      + 'met, and which documents they handled.',
    unit: 'committee',
    searchPlaceholder: 'Search by committee name…',
    scope: 'in cycle {cycle}',
    noResults: 'No committee matches these filters.',
    backToList: 'Committees',
    kinds: {
      'állandó': 'Standing',
      eseti: 'Ad hoc',
      'vizsgáló': 'Inquiry',
      'nemzetiségi': 'Nationalities',
      'törvényalkotási': 'Legislative',
    },
    kindFilter: 'Filter by committee kind',
    allKinds: 'All',
    showSubcommittees: 'With subcommittees',
    subcommittee: 'subcommittee',
    subcommitteesOf: 'Subcommittee of {name}',
    sort: 'Sort',
    sorts: {
      official: 'Official order',
      name: 'By name',
      meetings: 'Meetings',
      duration: 'Time in session',
      members: 'Members',
    },
    upcoming: 'Upcoming meetings',
    upcomingNote: 'Meetings the committees have scheduled but not yet held.',
    cancelled: 'cancelled',
    membersShort: 'members',
    meetingsShort: 'meetings',
    chair: 'chair',
    roles: {
      chair: 'chair',
      'deputy-chair': 'deputy chair',
      member: 'member',
      other: 'other',
    },
    members: 'Members and officers',
    // The committee sheet's tabs (§6F / BIZ-4). The two document lists keep the
    // names their count cards give them, so the tab and the number a reader
    // clicked read the same.
    overviewTab: 'Overview',
    membersTab: 'Members',
    formerMembers: 'Former members',
    formerMembersNote: 'People whose seat ended during the cycle.',
    noMembers: 'No membership is recorded for this committee.',
    subcommittees: 'Subcommittees',
    meetings: 'Meetings',
    noMeetings: 'No meeting is recorded for this committee.',
    minutes: 'Minutes',
    noMinutes: 'No published minutes',
    quorum: 'Quorum',
    duration: 'Duration',
    date: 'Date',
    meetingKind: 'Kind',
    documents: 'Documents',
    discussed: 'Documents handled',
    tabled: 'Documents tabled',
    noDocuments: 'No such document in this cycle.',
    referredAt: 'Referred',
    committeeStatus: 'Committee stage',
    sponsors: 'Submitted by',
    more: 'Show {count} more',
    site: 'Committee website',
    parlament: 'Committee page on parlament.hu',
    email: 'Contact',
    created: 'Created',
    ended: 'Dissolved',
    profileTitle: 'Committee seats',
    profileEmpty: 'No committee seat recorded for this cycle.',
    current: 'current',
    until: '–{date}',
    since: '{date}–',
    methodology: 'Committee data comes from parlament.hu\'s own committee '
      + 'registry. Membership is assembled from two queries: the roster gives the '
      + 'composition as it stands (for a closed cycle, at its end), and the '
      + 'changes listing gives dated terms. For a closed cycle the second is '
      + 'complete — every seat ends when the term does — while for the running '
      + 'cycle it holds only the changes so far, which is why both are shown. '
      + 'Meeting counts and durations are the source\'s own totals, which count '
      + 'more sittings than it lists individually; both figures are reported. '
      + 'The minutes PDF is linked, never copied; the text read out of it is '
      + 'shown, because committee debate is published nowhere else. That text '
      + 'comes from machine-reading the PDF — the linked original is always the '
      + 'authoritative version. Recordings come from the National Assembly\'s '
      + 'own YouTube channel and are matched to sittings by the date and '
      + 'committee name in the video title; the channel published nothing '
      + 'before February 2024. The recording plays here, beside the minutes; '
      + 'the player loads from YouTube, in its privacy-enhanced mode, only '
      + 'once it is started. Where the minutes are published too, the '
      + 'recording\'s sound is transcribed by speech recognition (Whisper) and '
      + 'that transcript is aligned to the text of the minutes: a click on a '
      + 'sentence starts the video there, and during playback the sentence '
      + 'being spoken is highlighted. The highlighted text is always the '
      + 'minutes\', never the machine transcript; a sentence that could not be '
      + 'placed in the recording can be read but not played.',
    // The minutes viewer (BIZ-15).
    openMinutes: 'Open the minutes',
    minutesTitle: 'Minutes',
    minutesOf: '{committee} — meeting {number}',
    minutesSource: 'Original PDF',
    minutesUnavailable: 'The minutes of this sitting could not be read.',
    minutesNotParsed: 'The minutes PDF is published, but its text has not been read yet.',
    // A recording and nothing else (BIZ-27): the stream is up the same day,
    // the minutes follow weeks later.
    recordingOnly: 'No minutes have been published for this sitting yet — for '
      + 'now there is only the recording.',
    // Only the reports (BIZ-36): they are filed the day the committee sat.
    reportsOnly: 'No minutes have been published for this sitting yet — for '
      + 'now there are only the committee\'s reports.',
    recordingAndReports: 'No minutes have been published for this sitting yet — for '
      + 'now there are the recording and the committee\'s reports.',
    backToCommittee: 'Back to the committee',
    agenda: 'Proposed agenda',
    // The sitting's agenda on hovering a list row (BIZ-4b) — the committee
    // counterpart of the sitting day's word-cloud preview.
    agendaPreview: 'On the agenda',
    agendaMore: 'and {count} more agenda points',
    participants: 'Who was present',
    transcript: 'The record of the sitting',
    present: 'Members present',
    chairs: 'In the chair',
    proxies: 'Gave a proxy',
    proxyHeldBy: 'held by {name}',
    staff: 'Committee secretariat',
    guests: 'Invited guests',
    venue: 'Venue',
    opened: 'Started',
    ended2: 'Ended',
    closedSession: 'Partly closed sitting — only the open agenda points',
    speechCount: '{count} contributions',
    speakerCount: '{count} speakers',
    chairLabel: 'chair',
    filterSpeaker: 'Filter by speaker',
    allSpeakers: 'All speakers',
    jumpToAgenda: 'Jump to agenda point',
    searchInMinutes: 'Search these minutes…',
    noMatch: 'Nothing in these minutes matches.',
    matches: '{count} matches',
    // One speech's bubble (BIZ-15): its own address, and the mark for the same
    // speaker carrying on past an agenda heading.
    speechLink: 'Link to this speech',
    speechContinued: 'continued',
    speechContinuedNote: 'The same speaker carrying on under the new agenda point; the minutes do not print the name again here.',
    // Recordings (BIZ-16).
    videos: 'Recordings',
    video: 'Recording',
    watch: 'Watch',
    videoPart: 'continued',
    // On a meeting row the recording is the channel's mark alone; this names it
    // for a screen reader and on hover.
    watchOnYoutube: 'Watch on YouTube',
    noVideos: 'No recording of this committee.',
    videoCoverage: 'The National Assembly\'s YouTube channel has recordings '
      + 'from {from} onwards; nothing was broadcast publicly before that.',
    videoUnmatched: 'No meeting in the registry matches this recording.',
    // The embedded player and its sync with the minutes (BIZ-30).
    part: 'Part {n}',
    playRecording: 'Play the recording',
    playFromHere: 'Play from this speech',
    playerConsent: 'The player loads from YouTube only once you start it.',
    playerError: 'This recording cannot be played here — it can be watched on YouTube.',
    syncNote: 'Click a sentence to play the recording from there; while it plays, the sentence being spoken is highlighted and followed.',
  },
  portfolios: {
    title: 'Portfolios',
    intro: 'Which ministry was asked what, which portfolio laid which documents '
      + 'before the House, and what its ministers said in plenary. A portfolio is '
      + 'the institution behind the offices: the ministerial, state-secretary and '
      + 'ministry forms the record uses — "belügyminiszter", "Belügyminisztérium '
      + 'államtitkára", "kormány (belügyminiszter)" — all belong to one portfolio.',
    unit: 'portfolios',
    searchPlaceholder: 'Search by portfolio name…',
    scope: 'in {cycle}',
    noResults: 'No portfolio matches these filters.',
    backToList: 'Portfolios',
    kinds: {
      ministry: 'Ministries',
      pm: 'Prime Minister',
      'no-portfolio': 'Ministers without portfolio',
      other: 'Other government offices',
      body: 'Independent state bodies',
    },
    bodyNote: 'Not part of the government, but they answer to the House and '
      + 'reply to members\' questions in the same way.',
    answered: 'questions answered',
    submitted: 'documents submitted',
    speeches: 'speeches',
    answeredShort: 'questions',
    submittedShort: 'documents',
    speechesShort: 'speeches',
    medianDays: 'days — median time to answer a written question',
    holders: 'Who held it',
    holdersMore: '{count} more office holders',
    holdersFewer: 'Show fewer',
    // Only a few of a tárca's leads fit on a list row; the profile has the rest.
    leadsMore: '+{count} more',
    trendTitle: 'Questions answered per year',
    trendCaption: 'Questions answered by this portfolio, per year.',
    emptyPanel: 'Nothing of this kind in the selected cycle.',
    noAgenda: 'No agenda item',
    aliases: 'Labels collated',
    answeredNote: 'Only answered questions are listed for now: the documents\' '
      + 'addressee has not been ingested yet, so questions left unanswered do not '
      + 'appear here and no answer rate is shown.',
    speechCoverage: 'The office a speaker spoke in is only recorded for the cycles '
      + 'we have re-ingested since — elsewhere a zero means we have no such data '
      + 'for that cycle, not that the portfolio never spoke.',
    methodology: 'A portfolio is identified from the source\'s own labels: the '
      + 'answering office on a document event, the government submitter '
      + '("kormány (…)"), the office recorded on a speech, and the office-holder '
      + 'registry\'s terms. A hand-reviewed, published table maps those labels to '
      + 'portfolios; a label the table does not cover stands alone under its own '
      + 'name rather than being folded into a neighbour. Renames are not merged: '
      + 'the Nemzeti Erőforrás Minisztérium and the Emberi Erőforrások '
      + 'Minisztériuma are listed separately, because the succession is not '
      + 'something the data states. Personal commissions (miniszterelnöki biztos, '
      + 'kormánymegbízott) belong to no portfolio and are left out.',
  },
  lookup: {
    title: 'Find your MP',
    intro: 'Enter your settlement and we will show which single-member constituency '
      + 'it belongs to, and who represents it. Most settlements have a single '
      + 'constituency; larger cities and Budapest districts are divided between '
      + 'several — for those, pick yours on the map.',
    searchLabel: 'Settlement',
    searchPlaceholder: 'e.g. Debrecen, Pécs, Budapest 09. kerület…',
    searchHint: 'Accents don\'t matter, and Budapest districts are also found as '
      + '"V. kerület" or "5. kerület".',
    clear: 'Clear',
    noSettlement: 'No such settlement. Try a shorter part of the name.',
    splitBadge: '{count} constituencies',
    singleAnswer: 'All of {name} lies in {constituency}.',
    splitAnswer: '{name} is divided between {count} single-member constituencies.',
    splitHelp: 'Pick the part of the settlement you live in on the map — or choose '
      + 'directly from the list.',
    pickerLabel: 'The settlement\'s constituencies',
    pickPrompt: 'Choose a constituency to see its representative.',
    mapLabel: 'Map of the settlement\'s constituencies',
    mapAriaFor: 'Map of the constituencies of {name} — click the part where you live',
    mapFailed: 'The map could not be loaded. You can also pick the constituency from the list below.',
    noGeometry: 'Constituency boundaries are unavailable right now; please choose from the list.',
    noMp: 'We found no representative for this constituency in our database.',
    noConstituency: 'We found no constituency for this settlement.',
    writeEmail: 'Write an email',
    copyEmailOf: 'Copy email address: {email}',
    emailCopied: 'Copied!',
    emailCopiedOf: '{email} copied to the clipboard.',
    noEmail: 'No public email address for this representative.',
    scope: 'This answer applies to the {cycle} term: constituency boundaries may be '
      + 'redrawn before each election.',
    listNote: 'Besides the single-member constituency MP, representatives elected '
      + 'from the national list are also members of the Assembly, but they are not '
      + 'tied to a constituency.',
    listNoteLink: 'All representatives',
    unavailable: 'Constituency data is currently unavailable (the National Election '
      + 'Office source is not responding). Please try again later.',
    methodology: 'Methodology & data source',
    methodologyText: 'The settlement-to-constituency mapping and the constituency '
      + 'boundaries come from the National Election Office; the representatives and '
      + 'their mandates come from parlament.hu. Single-member constituency boundaries '
      + 'may be redrawn for each election, so this answer applies to the term that '
      + 'election produced — not to the term selected in the header. The '
      + 'representative shown won their mandate in that constituency.',
    sourceLine: 'Constituency data source: {name} —',
  },
  profile: {
    speeches: 'Speeches',
    questions: 'Submitted questions & interpellations',
    bills: 'Submitted bills & resolution proposals',
    otherDocuments: 'Other submitted documents',
    statistics: 'Statistics', biography: 'Details', office: 'Office', mandate: 'Mandate',
    // Terminated mandate (REP-14): a seat given up before the term ended, with
    // parlament.hu's own reason and the MPs on either side of the handover. The
    // reason itself is upstream's Hungarian wording, shown verbatim.
    mandateEndedNote: 'The mandate ended before the term did.',
    mandateTermNote: 'How long the mandate was held in this cycle.',
    predecessor: 'Predecessor in the seat',
    successor: 'Successor in the seat',
    officeHistory: 'Offices held',
    officeTermApprox: 'at least {range}',
    officeTermSince: 'since at least {date}',
    officeTermNote: 'The period this office was held.',
    officeTermSpeechesNote: 'The exact term is not reported; the dates come from their speeches — when they spoke holding this office.',
    constituency: 'Constituency',
    education: 'Highest education', email: 'Email', website: 'Website', committees: 'Committee memberships',
    factionHistory: 'Faction history', wikipedia: 'Wikipedia', kmonitor: 'K-Monitor', cv: 'CV',
    parlament: 'parlament.hu profile',
    assetDeclarations: 'Asset declarations',
    assetDeclarationsNote: 'Asset declarations as the National Assembly publishes them; every entry links to the original. For the PDFs published on the parlament.hu profile page, the date is when the declared assets were held, the point in time the declaration describes. For declarations filed in the electronic declaration system from 2026, the date is when the declaration was finalised, and their public contents are shown too, from the system\'s daily data file, as the declarant filed them. The list covers every cycle, regardless of the selected one.',
    assetDeclarationDate: 'assets as of {date}',
    assetDeclarationMissing: 'No published document',
    assetDeclarationDeadline: 'filing deadline: {date}',
    // EVNYR declarations (REP-18): titled by their type, dated by finalisation.
    declarationTitle: '{type} declaration',
    declarationTitleUntyped: 'Asset declaration',
    declarationTypes: { nyito: 'Opening', eves: 'Annual', zaro: 'Closing' },
    declarationFinalized: 'finalised {date}',
    declarationContents: 'Contents of the declaration',
    declarationSource: 'Source: the National Assembly\'s electronic asset-declaration system, daily data file of {date}. The data is shown as the declarant filed it, unchanged: amounts are neither added up nor converted.',
    // Remuneration (REP-17). THE FIGURE IS OFFICIAL: parlament.hu publishes it
    // monthly. The statute only explains it — divided by the base it yields the
    // rate and the section. The page never says "earns this much": this is the
    // parliamentary fee, without expense frames or any other public salary.
    salary: 'Remuneration',
    // The card's title once the declared income (REP-19) is on it too, and the
    // fee's own heading inside it.
    income: 'Income',
    salaryFee: 'Parliamentary fee',
    salaryPerMonth: 'HUF / month (gross)',
    salaryMonth: 'fee for {month}',
    salarySource: 'Source: parlament.hu — the representative\'s published monthly gross fee.',
    salaryBasis: 'That is {multiplier}× the §{section} base ({amount} HUF).',
    salaryBasisSections: 'In the statute this rate is set by {sections}.',
    salaryBasisRole: 'The representative holds this office: {role} (§{section}).',
    salaryBasisInexact: 'This amount is not a whole multiple of the base ({multiplier}×), so it cannot be tied to any single statutory rate.',
    salaryBaseFormula: 'The law sets the base at {formula}; this amount has applied since {date}.',
    salaryNote: 'The National Assembly publishes each representative\'s monthly gross fee, and the amount shown here is that official figure, not a calculated one. The statute (Act XXXVI of 2012) is only used to explain it: every fee is some multiple of the §104(1) base, so dividing the amount by the base recovers which statutory rate it was paid at. Where someone holds several offices at once the law pays the highest (§105(7)) — they are not added together.',
    salaryHistory: 'Earlier months',
    salaryCaveatExpenses: 'Excludes expense frames (accommodation, office, staff and travel) — those are reimbursements against a budget rather than income, and how much of a frame was drawn is not published.',
    salaryCaveatGovernment: 'This representative also holds a government office: under §106(2) the parliamentary fee is paid on top of a government salary set by a different law, so the figure here is only part of what they are paid.',
    salaryCaveatPartialMonth: 'This month shows a part or reduced fee: either the fragment of a month in which a mandate began or ended, or a deduction for absence under §107.',
    // Offices named as the statute names them, since the cited section is its text.
    salaryRole: {
      house_speaker: 'Speaker of the National Assembly',
      faction_leader: 'leader of a parliamentary group',
      deputy_speaker: 'Deputy Speaker',
      house_steward: 'House Steward',
      faction_deputy: 'deputy leader of a parliamentary group',
      committee_chair: 'chair of a standing committee',
      notary: 'Notary of the National Assembly',
      committee_vice: 'deputy chair of a standing committee',
      multi_committee: 'seat on the Legislative Committee or on at least two standing committees',
      one_committee: 'seat on a standing committee',
      member: 'parliamentary mandate',
    },
    // Astrological signs (REP-16). Openly trivia: derived from the Wikidata birth
    // date, of no analytical value. Keys are language-neutral; labels live here.
    zodiac: 'Star sign',
    chineseZodiac: 'Chinese zodiac',
    // On the profile the signs sit behind a spoiler — the page opens showing only
    // the ⛎ glyph. This label is the button's only readable content, so it says
    // what pressing it does (A11Y-1).
    zodiacReveal: 'Show star signs',
    zodiacHide: 'Hide star signs',
    zodiacNote: 'Curiosity only, not analysis: both signs follow from the birth date on the person\'s Wikidata entry (the sun sign from the date, the animal year aligned to the Chinese lunar new year). There is no connection whatsoever between them and the person\'s work, and Parlamonitor builds no statistics on them. Where no day-precision birth date exists, no sign is shown.',
    zodiacSign: {
      aries: 'Aries', taurus: 'Taurus', gemini: 'Gemini', cancer: 'Cancer',
      leo: 'Leo', virgo: 'Virgo', libra: 'Libra', scorpio: 'Scorpio',
      sagittarius: 'Sagittarius', capricorn: 'Capricorn', aquarius: 'Aquarius',
      pisces: 'Pisces',
    },
    chineseSign: {
      rat: 'Rat', ox: 'Ox', tiger: 'Tiger', rabbit: 'Rabbit',
      dragon: 'Dragon', snake: 'Snake', horse: 'Horse', goat: 'Goat',
      monkey: 'Monkey', rooster: 'Rooster', dog: 'Dog', pig: 'Pig',
    },
    totalSpeeches: 'Number of speeches',
    totalSpeakingTime: 'Total speaking time', billsSubmitted: 'Bills submitted',
    votesAbsent: 'Occasions with no vote cast',
    voteBreakdown: 'Voting participation',
    vbUnit: 'votes',
    vbVoted: 'Voted',
    vbNovote: 'Present, did not vote',
    vbAbsent: 'Excused absence',
    vbNotPresent: 'Not present',
    vbNotMp: 'Not an MP at the time',
    vbNotMpNote: 'These votes took place before (or after) their mandate, so they are not counted in the participation total.',
    billsUnavailable: 'Bills-submitted data will be available once the Bills module ships.',
    // Speech topics (TOPIC-10) — the member's own mix, read against the House's.
    topics: 'Speech topics',
    topicsOwn: 'This member',
    topicsHouse: 'The whole House',
    topicsCaption: 'How this member’s classified policy text divides between topics',
    topicsHelp: 'A machine classifier sorts the text of every speech into the 21 '
      + 'policy topics of the international CAP codebook, paragraph by paragraph, '
      + 'at a {threshold}% confidence threshold. The bars show how the member’s own '
      + 'classified text divides, weighted by words; procedural and courtesy '
      + 'passages (“other”) are excluded, and speeches made from the chair never '
      + 'reach the model at all.',
    topicsReferenceNote: 'The vertical tick is what the House as a whole gave that '
      + 'topic over the same period. Without it the figure misleads: what a member '
      + 'talks about is mostly whatever was on the agenda.',
    topicsCaveat: 'Indicative machine classification — not an official designation, '
      + 'and not a list of the member’s specialisms.',
    topicsCoverage: '{pct} of their speeches carry a topic ({n} / {total}); on the '
      + 'rest the model says nothing.',
    topicsShowAll: 'All {n} topics',
    topicsAnalysis: 'Topics: what Parliament is about',
    activity: 'Activity',
    activityHelp: 'Daily activity: the number of speeches given and documents submitted on that day. Darker means more activity. We got the idea from GitHub\'s similar chart.',
    activityAriaLabel: 'Activity calendar: {days} active days',
    activityDocs: 'documents',
    activityWindow: 'Shows at most the last 200 days.',
    methodology: 'Methodology', scope: 'Data scope',
    sessionsCovered: 'sittings covered', noSpeeches: 'No speeches on record.', viewSpeech: 'View',
    speechesDayCount: 'speeches', speechesLoadError: 'Could not load speeches.',
    searchSpeeches: 'Search their speeches',
    // The committee speeches section (BIZ-35).
    plenarySpeeches: 'Plenary speeches',
    committeeSpeeches: 'Committee speeches',
    committeeSpeechesNote: 'Speeches read out of the committee sittings\' '
      + 'minutes, by sitting. The minutes record no timings, so the length of '
      + 'what was said is given in words rather than speaking time, and none of '
      + 'these speeches count towards the plenary statistics. Speakers are '
      + 'identified by the name the minutes print, so the odd contribution may '
      + 'be missing; and minutes are published weeks after a sitting, so the most '
      + 'recent sittings may not be listed yet.',
    committeeSpeechesChairNote: 'Turns taken while chairing the sitting are '
      + 'included, and marked: a committee chair speaks to the substance too, not '
      + 'only runs the sitting.',
    committeeSummary: 'at {sittings} committee sittings, {words} words in all',
    committeeChairTotal: '{n} of these speeches while chairing',
    committeeChairing: 'chairing',
    committeeCoverage: 'Committee minutes have only been read for this period: '
      + '{cycles}. Sittings from the rest of the selected period are therefore '
      + 'not listed here.',
    committeeOpenMinutes: 'The full minutes of the sitting',
    searchCommitteeSpeeches: 'Search their committee speeches',
    showMore: 'Show more', showLess: 'Show less',
    showingFirst: 'Showing the first {n} items.',
    present: 'present',
    votes: 'Votes', votesDayCount: 'votes', votesLoadError: 'Could not load votes.',
    votesNote: "The representative's recorded roll-call votes in processed divisions.",
    noVotes: 'No recorded roll-call votes.', viewVote: 'View vote', allVotes: 'View all votes',
  },
  // Comparison (REP-15): speakers side by side, spec-sheet style.
  // The contents of an EVNYR asset declaration (REP-18), section by section in
  // the order of the House's own form. Block keys are upstream's paths with the
  // dots made underscores (message keys cannot hold dots). The values are always
  // shown as filed, in Hungarian.
  declaration: {
    sections: {
      realEstate: 'Real estate', movables: 'High-value movable property', claims: 'Claims and savings',
      debts: 'Debts', gifts: 'Protocol gifts', otherNotes: 'Other remarks',
      income: 'Income declaration', interests: 'Economic interests',
      unknown: 'Other data',
    },
    blocks: {
      ingatlanok: 'Real estate',
      nagyErtekuIngosagok_szemelygepjarmuvek: 'Cars',
      nagyErtekuIngosagok_tehergepjarmuvek: 'Lorries and buses',
      nagyErtekuIngosagok_motorkerekparok: 'Motorcycles',
      nagyErtekuIngosagok_viziLegiJarmuvek: 'Boats and aircraft',
      nagyErtekuIngosagok_vedettMualkotasok: 'Protected works of art',
      nagyErtekuIngosagok_vedettGyujtemenyek: 'Protected collections',
      nagyErtekuIngosagok_egyebIngosagok: 'Other high-value movables',
      kovetelesek_ertekpapirok: 'Securities and investments',
      kovetelesek_szamlakovetelesek: 'Bank accounts and deposits',
      kovetelesek_keszpenz: 'Cash',
      kovetelesek_szerzodesesKovetelesek: 'Contractual claims',
      tartozasok_koztartozasok: 'Public debts',
      tartozasok_hitelintezetiTartozasok: 'Debts to credit institutions',
      tartozasok_maganszemelyiTartozasok: 'Debts to private persons',
      protokollAjandekok: 'Protocol gifts',
      egyebKozlendok: 'Other remarks',
      jovedelemnyilatkozat_korabbiFoglalkozasok: 'Occupations and posts in the previous three years',
      jovedelemnyilatkozat_jelenlegiTevekenysegek: 'Current income-earning activities',
      gazdasagiErdekeltseg_tagsagok: 'Memberships and posts in organisations',
      gazdasagiErdekeltseg_tarsasagiErdekeltsegek: 'Interests in companies',
      gazdasagiErdekeltseg_egyebErdekek: 'Other interests',
      gazdasagiErdekeltseg_nyilatkozattetelHelye: 'Place of declaration',
    },
    fields: {
      telepules: 'Settlement', teruletNagysag: 'Plot area', muvelesiAg: 'Land use',
      epuletJelleg: 'Building type', alapterulet: 'Floor area', jogiJelleg: 'Legal type',
      jogallas: 'Legal status', tulajdoniHanyad: 'Ownership share', szerzesJogcime: 'Acquired by',
      jogviszonyKezdete: 'Acquired on', szerzesEllenerteke: 'Consideration paid',
      jarmuJellege: 'Kind', jarmuTipusa: 'Make and model', szerzesIdeje: 'Acquired on',
      megnevezes: 'Description', isin: 'ISIN', nevErtek: 'Value',
      atvaltasiArfolyam: 'Exchange rate', swiftBic: 'SWIFT/BIC', osszeg: 'Amount',
      szerzodesIdeje: 'Contract date', jelleg: 'Kind', ajandekozoNeve: 'Given by',
      reszesultDijazasban: 'Was paid', reszesulDijazasban: 'Is paid',
      haviJovedelem: 'Average monthly income', kifizetoSzemelye: 'Paid by',
      szervezetNeve: 'Organisation', tagsag: 'Membership or post', tarsasagNeve: 'Company',
      erdekeltsegFormaja: 'Form of interest', tulajdoniArany: 'Ownership share',
      leiras: 'Description',
    },
    yes: 'yes', no: 'no',
    empty: 'The public part of this declaration contains no data.',
  },
  // The income listed in the newest EVNYR declaration (REP-19), on the income
  // card under the fee: the declarant's own free-text amounts read as numbers,
  // never added up.
  income: {
    title: 'Income stated in the asset declaration',
    otherTitle: 'Other income stated in the asset declaration',
    note: 'The income listed from the asset declaration is the declarant\'s own, unverified, taken from their newest declaration in the National Assembly\'s electronic declaration system (daily data file). The "average monthly income" field is free text, and the amount is read from it; where the text says more than a number (a year, "approx.", a range) the original is shown under it, and where no single amount can be read from it, only the original is shown. Gross or net is stated only where the declarant said which. A number written without a currency is taken as forints, since the declaration asks for an exchange rate alongside any amount in another currency. The amounts are neither added up nor converted: they can mix gross and net, monthly and yearly, current and from the three years before.',
    huf: 'HUF',
    approx: 'approx.',
    per: { year: '/ year', week: '/ week', day: '/ day', hour: '/ hour', occasion: '/ occasion', once: 'one-off', month: '/ month' },
    basis: { gross: 'gross', net: 'net' },
    rate: 'exchange rate: {rate}',
    asFiled: 'as filed',
    notGiven: 'no amount given',
    noPay: 'unpaid',
    unnamed: 'unnamed',
    multiple: 'Several amounts in one field: none is picked, and they are not added up.',
    unparsed: 'No single amount can be read from this text.',
    parliamentary: 'This is the parliamentary mandate itself: the official published amount is shown above.',
    unpaid: 'One unpaid membership or post is not listed. | {n} unpaid memberships or posts are not listed.',
    empty: 'The public part of the declaration lists no income.',
    caveat: 'The declarant\'s own, unverified figures. They are not added up: they can mix gross and net, monthly and yearly, current and earlier amounts.',
  },
  compare: {
    title: 'Compare speakers',
    intro: 'Up to {max} speakers side by side, the same figure on every row.',
    tableCaption: 'Comparison table: one figure per row, one speaker per column.',
    compareAction: 'Compare', compareWith: 'Compare with others',
    emptyLead: 'Pick speakers and put them side by side.',
    emptyHint: 'You can start a comparison from any speaker\'s profile.',
    addPerson: 'Add a speaker', close: 'Close',
    pickerHint: 'Start typing a name, or pick from the cycle\'s most active speakers.',
    alreadyIn: 'already there',
    remove: 'Remove {name} from the comparison',
    needTwo: 'Add one more speaker so there is something to compare against.',
    missing: 'No speaker found with this id: {ids}. That column was left out.',
    dropped: 'At most {n} speakers can be compared at once; the rest were left out.',
    diffOnly: 'Differences only', diffOnlyCount: '{n} identical rows',
    // Neutral by design: the page reports who spoke more, not who is better.
    largest: 'the largest value in this row',
    // Two different empty cells: the notion does not apply to this person, vs.
    // it applies and we simply don't know it. Conflating them is a factual error.
    na: 'not applicable',
    unknown: 'no data',
    sectionWho: 'Who they are', sectionSpeech: 'Speeches',
    sectionDocs: 'Submitted motions', sectionVotes: 'Voting', sectionOther: 'Career',
    avgSpeech: 'Average speech length',
    avgSpeechNote: 'Total speaking time divided by the number of speeches: whether the total is made of many short interjections or a few long addresses.',
    sentences: 'Sentences',
    speakingDays: 'Sitting days with a speech',
    speakingDaysNote: 'The number of processed sitting days on which the speaker took the floor at least once.',
    ownMotionsNote: 'parlament.hu\'s own statistic on the MP\'s own motions. The rows below count the motions Parlamonitor has processed, by type, so the two numbers need not match.',
    rollCalls: 'Roll-call votes',
    rollCallsNote: 'The roll-call votes the MP has a recorded vote in. Quorum-establishment votes are excluded, as they are from parlament.hu\'s own statistics.',
    careerNote: 'This figure covers the whole career, not only the selected cycle.',
    profileRow: 'Profile', openProfile: 'Open profile',
  },
  factions: {
    title: 'Factions', subtitle: 'Aggregate statistics on the speeches of the MPs in each faction.',
    members: 'members', membersLink: 'members', speeches: 'speeches',
    speakingTime: 'speaking time', avgPerMp: 'avg / MP', methodology: 'Methodology',
  },
  bills: {
    title: 'Bills', subtitle: 'Bills submitted to the National Assembly.',
    figyusz: 'Use Figyusz! notifications to follow parliamentary documents!',
    searchPlaceholder: 'Search the title or bill number…', period: 'Cycle', status: 'Status',
    // The machine-read label (TOPIC-8); the filter returns exactly the rows
    // whose chip shows it.
    topic: 'Topic',
    sortNumber: 'By bill number', sortDate: 'By submission',
    sortUpdated: 'By last update', updated: 'updated', count: 'bills',
    bySponsor: 'Submitter', viewProfile: 'View profile', clearSponsor: 'Clear filter',
    noResults: 'No matching bills.', submitters: 'Submitters',
    submitterPortfolio: 'Open portfolio page',
    submittedDate: 'Submission date',
    updatedDate: 'Last update',
    updatedDateHint: 'The latest date recorded for the document on parlament.hu: an event, committee event, ' +
      'vote, document, dependent motion or promulgation. Deadlines do not count.',
    timeline: "The bill's progress",
    timelineNote: 'Legislative stages in order; completed steps are highlighted, upcoming ones dimmed.',
    stageDone: 'completed', stageCurrent: 'current status', stagePending: 'not yet reached',
    source: 'Source', openText: 'Bill text (PDF)',
    showDocument: 'Show document', hideDocument: 'Hide document', openInNewTab: 'Open in new tab',
    noText: 'No downloadable text is available for this bill.',
    viewOnParlament: 'View on parlament.hu',
    votes: 'Votes',
    viewRollCall: 'Roll-call result',
    yes: 'Yes', no: 'No', abstain: 'Abstain', voteTag: 'vote',
    // The derived figures the vote cards in the Votes list carry — same numbers,
    // same wording (cf. votes.attendance / votes.crossVoting).
    attendance: 'Attendance',
    attendanceTitle: 'Attendance: {present} votes cast out of {seats} seats. ' +
      '“Present, did not vote” and “excused absent” do not count as attendance.',
    crossVoting: 'against faction line',
    crossVotingTitle: '{n} representatives voted against their own faction’s position — ' +
      '{pct} of the votes cast. The Assembly’s own “frakcióval szemben” figure.',
    events: 'Bill events',
    speechNumber: 'Speech no.',
    viewSpeech: 'View this speech',
    videoAnswer: 'Video answer',
    openInViewer: 'Open the full speech with transcript',
    debates: 'Debate speeches',
    debatesNote: 'The plenary speeches between the opening and closing of the debate, in order. Click a speech to watch it on video.',
    debateSpeechCount: 'speeches',
    noTranscript: 'No transcript',
    showAllSpeeches: 'Show all {n} speeches',
    showAllMotions: 'Show all {n} motions',
    showLess: 'Show less',
    committeeEvents: 'Committee events',
    committees: 'Negotiating committees',
    deadlines: 'Deadlines',
    motions: 'Non-self-standing motions',
    motionSummary: 'Non-self-standing motions — summary by type',
    documents: 'Justifications & background',
    date: 'Date', event: 'Event', committee: 'Committee',
    amendment: 'Amendment', report: 'Report',
    name: 'Name', deadline: 'Deadline', reference: 'Reference',
    type: 'Type', valid: 'Valid', withdrawn: 'Withdrawn', total: 'Total',
    meta: {
      subtype: 'Type', character: 'Character', negotiationMode: 'Negotiation mode',
      currentEvent: 'Current event', promulgationNumber: 'Promulgation no.',
      mkNumber: 'Official Gazette no.', promulgationDate: 'Promulgation date',
      lastModifier: 'Last amending bill no.', remark: 'Remark',
      kozlony: 'Official Gazette',
    },
    kozlonyLink: 'View in the Magyar Közlöny',
    docKind: { justification: 'Justification', background: 'Background' },
  },
  // What a bill changes (BILL-14..16).
  lawChanges: {
    title: 'What would it change in the law?',
    titleAdopted: 'What did it change in the law?',
    methodNjt: 'From the official texts of the National Legislation Database (njt.hu): each law as in force on the day {act} was promulgated, against its amended text.',
    methodComputed: 'Machine comparison: the amending provisions of {source} applied to the newest text of each law in the National Legislation Database. For information only — the bill may still change and the processing can be wrong; the authoritative text is the document itself.',
    methodComputedAdopted: 'Machine comparison: {source} applied to each law as in force on promulgation (the National Legislation Database publishes the amended text within three working days of promulgation). For information only.',
    methodMixed: 'From the official texts of the National Legislation Database ({act}); for the laws marked “machine” — where the database does not attribute the change to this act, e.g. because the act repeals the whole law — the bill\'s text was applied by machine.',
    computedBadge: 'machine',
    computedBadgeTitle: 'Machine comparison: the bill\'s text applied to the law. For information only.',
    sourceConsolidated: 'the consolidated text {number}',
    sourceBill: 'bill {number}',
    summary: '{laws} law(s), {changes} provision(s) in total',
    count: '{n} provision(s)',
    statesNjt: 'Compared: the text in force from {from} and from {to}.',
    stateComputed: 'Compared with the text in force from {from}.',
    includes: 'The bills Parliament has already passed but njt.hu does not carry yet were applied to it first:',
    openNjt: 'The law on njt.hu',
    openUnit: 'This provision on njt.hu',
    byAct: 'amended by {act} {provisions}',
    byBill: 'bill {provisions}',
    kind: { new: 'new', modified: 'amended', repealed: 'repealed' },
    loading: 'Loading…',
    loadFailed: 'Could not be loaded.',
    scan: 'The bill was filed on paper (a scan), so its changes cannot be read by machine.',
    unresolvedShow: 'Amendments not applied by machine ({n})',
    unresolvedHide: 'Hide',
    unresolvedNote: 'These amendments could not be applied to the law automatically, so the bill\'s own wording is quoted.',
  },
  lawFull: {
    open: 'Full text of the law',
    openAt: 'in the law\'s text',
    openAtTitle: 'Show this change in the full text of the law',
    close: 'Close',
    modeLabel: 'Show',
    modeFull: 'Full text',
    modeContext: 'Around the changes only',
    prev: 'Previous change',
    next: 'Next change',
    position: '{i} / {n}',
    positionLabel: 'Change {i} of {n}',
    fold: 'Show {n} unchanged lines',
    flat: 'by machine, from the bill\'s text, without its layout',
    unavailable: 'The full text of this law is not available.',
  },
  evolution: {
    title: 'How did the bill change during the debate?',
    note: 'Differences between the text as submitted ({from}) and the consolidated text ({to}) — the bill merged with the Legislative Committee\'s summary amendment, which is what the House votes on.',
    unchanged: '{n} section(s) unchanged.',
    none: 'The consolidated text is the same as the bill as submitted.',
    showAll: 'Show all {n} changes',
    titlePart: 'Title and preamble',
    was: '({n} in the bill as submitted)',
    // a section of the bill itself: added by the consolidation, or left out of it
    kind: { new: 'new', repealed: 'dropped' },
  },
  // The committees' reports on bills (BIZ-36).
  // Governing side divided (SPL): the mark and the analysis.
  splits: {
    flag: 'Governing side divided',
    title: 'Where the governing side divided',
    lead: 'When was the governing side not united? Committee decisions against the proposer, '
      + 'and votes on which governing-party members voted differently.',
    caveat: 'A different vote is not necessarily an internal dispute. It can be a free vote, an '
      + 'abstention on an opposition proposal, or a button pressed by mistake. These records '
      + 'do not contain the reasons.',
    help1: 'We use three sources: the committees\' reports, the minutes of committee sittings '
      + 'and the plenary\'s roll-call votes. The governing side is made up of the groups that the '
      + 'Assembly\'s committee registry marks as governing.',
    help2: 'The list is not complete. Committee minutes are published weeks after the sitting '
      + 'and give only the totals, so there we show only the differences that follow with '
      + 'certainty from the numbers. Quorum checks, housekeeping votes and repeated votes are left out.',
    noSide: 'We have no data on which groups were on the governing side in this term. '
      + 'Pick a later term.',
    none: 'There is no such case in the selected period.',
    showAll: 'All {n} cases',
    untitled: 'Vote without an agenda title',
    inMinutes: 'in the minutes',
    toVote: 'Go to the vote | Go to the votes ({n})',
    offLine: '{n} votes ({pct}%) differed from the group\'s most common vote',
    proof: 'Members present or represented by proxy: {governing} from the governing side, {others} from elsewhere. '
      + 'The result is only possible if at least {n} governing-party votes differed from the rest.',
    proofAll: 'All {governing} members present or represented by proxy were from the governing side, '
      + 'so at least {n} governing-party votes differed from the rest.',
    reports: {
      title: 'The committee decided against the proposer',
      desc: 'Amendment points the committee did not support although the Government, or the '
        + 'bill\'s governing-side proposer, agreed with them. The reports do not say who voted how.',
      unread: 'We have not processed the committee reports of the selected period yet.',
      covered: 'So far we have processed the reports only for this period: {cycles}.',
      partial: 'Still processing: {read} of {filed} reports are done, so this list may grow.',
      noneSoFar: 'There is no such case in the reports processed so far.',
    },
    committee: {
      title: 'Divided committee votes',
      desc: 'Votes on which, given the announced result and who was present, at least {heads} '
        + 'governing-party votes must have differed from the rest. The minutes do not say whose. '
        + 'Votes on the same agenda item at one sitting count as one case.',
    },
    plenary: {
      title: 'Divided plenary votes',
      desc: 'Roll-call votes on which at least {share}% of a governing group\'s votes, and at '
        + 'least {plenaryHeads} of them, differed from the group\'s most common vote.',
    },
    hint: {
      presenter: 'The committee did not support this amendment, although the governing-side proposer agreed with it.',
      government: 'The committee did not support this amendment, although the Government agreed with it.',
      report: 'Amendment points the committee did not support although the governing-side proposer or the Government agreed with them: {n}.',
      committee: '{yes} for, {no} against, {abstain} abstaining: at least {n} governing-party votes differed from the rest.',
      plenary: '{name}: {yes} for, {no} against, {abstain} abstaining',
      billReports: 'A committee did not support an amendment that the governing-side proposer or the Government agreed with.',
      billCommittee: 'Governing-party votes were not united in a committee vote.',
      billPlenary: 'A governing group did not vote as one in a plenary vote.',
    },
  },
  committeeReports: {
    title: 'What did the committees decide?',
    hint: 'What the committees decided on the amendments tabled, point by point. It is read '
      + 'from the PDF reports the committees file, which give the decision but not how the '
      + 'members voted. A committee\'s support does not adopt an amendment: the plenary '
      + 'votes on it in the end.',
    tab: 'Reports',
    sittingTitle: 'Reports the committee adopted at this sitting',
    committeeIntro: 'The committee\'s reports on bills: what it decided on each amendment. '
      + 'The decision is not final, as the plenary votes on the amendments.',
    none: 'No report of this committee has been read.',
    count: '{n} report | {n} reports',
    kinds: {
      debate: 'Report on the detailed debate',
      summary: 'Summary report',
    },
    rule: 'House rule {ref}',
    openSitting: 'Open the committee sitting',
    openReport: 'Open report {number}',
    pdf: 'Report (PDF)',
    minority: 'Minority opinion (PDF)',
    minorityAttached: 'With a minority opinion',
    show: 'Details',
    showPoints: 'Decisions by point ({n})',
    hide: 'Close',
    loadFailed: 'The report could not be loaded.',
    unreadable: 'This report could not be read; the PDF can be opened.',
    unread: 'The document holds {n} decisions that cannot be read point by point. The PDF can be opened.',
    noPoints: 'The report holds no decision on an amendment.',
    scan: 'A scanned document: its text may contain recognition errors, and the proposed '
      + 'changes cannot be read from it.',
    scanText: 'The text of the amendment cannot be read from a scanned document. It is in the PDF.',
    facts: {
      noAmendments: 'No MP tabled an amendment.',
      noPosition: 'The committee took no position on the MPs\' amendments.',
      ownProposal: 'The committee proposed changes of its own as well.',
      noOwnProposal: 'The committee proposed no further changes.',
      filedDebate: 'The committee filed an amendment closing the detailed debate.',
      notFiledDebate: 'The committee filed no amendment closing the detailed debate.',
      filedSummary: 'The committee filed a summary amendment.',
      notFiledSummary: 'The committee filed no summary amendment.',
      overreaching: 'The committee also filed an overreaching amendment, one that goes '
        + 'beyond the bill\'s original subject.',
    },
    opinion: 'The committee\'s opinion',
    opinionMore: 'The whole opinion',
    opinionLess: 'Less',
    points: 'Amendment points',
    pointsHint: 'The committee decides on every point of an amendment separately. The '
      + '“submitter” is whoever tabled the bill or speaks for them; the “Government” is the '
      + 'Government\'s representative at the sitting. An amendment the committee finds to be '
      + 'against the House rules is not judged on its substance. Where a committee took an '
      + 'MP\'s amendment over into its own, “originally tabled by” says whose it was.',
    filter: 'Filter by the committee\'s decision',
    showAll: 'All {n} points',
    showAllReports: 'All {n} reports',
    pointCount: 'Amendment points: {n}',
    pointNo: 'Point {n}',
    motionPdf: 'Amendment (PDF)',
    origin: 'Originally tabled by',
    originChanged: 'Originally tabled, in other words, by',
    noTarget: 'Provision not named',
    showText: 'Text of the amendment',
    hideText: 'Hide the text',
    related: 'Points connected in substance: {list}',
    moreNames: 'and {n} more',
    fewerNames: 'fewer',
    verdict: {
      supported: 'Supported',
      modified: 'Kept with changes',
      rejected: 'Not supported',
      inadmissible: 'Against the House rules',
      unknown: 'Unreadable',
    },
    counts: {
      supported: 'supported',
      modified: 'kept with changes',
      rejected: 'not supported',
      inadmissible: 'against the House rules',
      unknown: 'unreadable',
    },
    outcome: {
      supported: 'supported it',
      modified: 'kept it with changes',
      rejected: 'did not support it',
      inadmissible: 'found it against the House rules',
    },
    who: { presenter: 'Submitter', government: 'Government' },
    position: { agrees: 'agrees', disagrees: 'disagrees', absent: 'was not present' },
    factionsTitle: 'Whose amendments did the committee support?',
    factionsHint: 'The amendment points tabled by MPs, from all the committee\'s reports read '
      + 'here. A point tabled jointly by several groups counts for each of them.',
    faction: 'Group',
    pointsShort: 'Points',
  },
  amendment: {
    show: 'Changes ({n} points)',
    hide: 'Hide changes',
    point: 'Point {n}',
    scan: 'Filed on paper (a scan) — the proposed changes cannot be read by machine; the document can be opened.',
    noPoints: 'No amendment points could be read from this document.',
    unmarked: 'the document does not mark deleted and inserted text',
  },
  diff: {
    inserted: 'inserted:',
    deleted: 'deleted:',
    legendIns: 'new text',
    legendDel: 'deleted text',
    expand: 'Show the full text',
    collapse: 'less',
  },
  documents: {
    title: 'All documents',
    subtitle: 'Every document (iromány) submitted to the National Assembly in one list: bills, resolution proposals, questions, reports and every other type. Bills and questions also have pages of their own, with filters specific to them.',
    // Scoped to one representative the list covers every document type, bills
    // included — matching how the profile's submitted-documents stat counts.
    sponsorTitle: 'Submitted documents',
    sponsorSubtitle: 'Documents submitted by one representative — every type, bills included.',
    bySponsor: 'Submitter',
    viewProfile: 'View profile',
    clearSponsor: 'Clear filter',
    searchPlaceholder: 'Search the title or document number…',
    type: 'Type', period: 'Cycle', status: 'Status',
    topic: 'Topic',
    verdict: 'Answer accepted',
    verdictAccepted: 'the MP accepted the answer',
    verdictRejected: 'the MP rejected the answer',
    verdictHint: 'Applies to interpellations only.',
    sortNumber: 'By document number', sortDate: 'By submission', count: 'documents',
    noResults: 'No matching documents.', submitters: 'Submitters',
    answeredBy: 'Answered by',
    mainType: {
      T: 'Bills', H: 'Resolution proposals', I: 'Interpellations',
      K: 'Questions', A: 'Immediate questions', B: 'Reports',
      S: 'Personnel decisions', Y: 'Briefings',
    },
  },
  // The question list (BILL-13) — the Bills section's middle tab. Its own
  // namespace, separate from `questions` (the Analyses Sankey's strings): the
  // two pages share a title, not their contents.
  questionList: {
    title: 'Questions',
    subtitle: 'MPs’ questions, written questions, interpellations and immediate questions — who asked, which ministry answered, and what became of the answer.',
    searchPlaceholder: 'Search the title or document number…',
    type: 'Question type',
    status: 'Status',
    topic: 'Topic',
    answer: 'Answer',
    answerAnswered: 'answered (either way)',
    answerOral: 'answered from the floor',
    answerWritten: 'answered in writing',
    answerUnanswered: 'no answer',
    // "No answer" is the absence of an answer event, not a ministry that failed
    // to reply: a recently submitted question may simply still be within its
    // statutory deadline (TRUST-1).
    answerHint: 'From the recorded document events. For a recently submitted question, “no answer” may just mean the deadline has not passed yet.',
    responder: 'Answering portfolio',
    verdict: 'Answer accepted',
    verdictAccepted: 'the MP accepted the answer',
    verdictRejected: 'the MP rejected the answer',
    verdictHint: 'Applies to interpellations only.',
    sortNumber: 'By document number',
    sortDate: 'By submission',
    count: 'questions',
    noResults: 'No matching questions.',
    answeredBy: 'Answered by',
    sankeyLead: 'Where do these questions travel from and to?',
    sankeyLink: 'Questions analysis',
  },
  questions: {
    title: 'Questions',
    subtitle: 'Who asks and who answers? The flow of MPs’ questions, interpellations and immediate questions from the asker’s faction to the answering ministry — optionally broken down by question type.',
    count: 'questions',
    noResults: 'No question data for this cycle.',
    chartCaption: 'Flow of questions from the asker’s faction to the answerer.',
    clickHint: 'Click a flow to list the questions behind it, or a node (type / faction / answerer) for all of its questions.',
    hideType: 'Hide question type',
    showType: 'Show question type',
    ungroupOther: 'Ungroup “Other ministry”',
    groupOther: 'Group “Other ministry”',
    openPortfolio: 'Open portfolio page',
    close: 'Close',
    askerHeading: 'Asker (faction)',
    typeHeading: 'Question type',
    answererHeading: 'Answerer',
    methodology: 'The asker is the faction of the MP who submitted the question; the answerer is the responding portfolio, whether answered orally or in writing. The source names the answerer by office ("Belügyminisztérium államtitkára", "belügyminiszter"); the Portfolios page\'s table collates those into one ministry, so a portfolio is a single node, and a label the table does not cover keeps its own name. Use “Show question type” to prepend a column that splits the flow by question type (interpellation, question, immediate question or written). Only the busiest ministries appear separately — the rest are pooled into an “Other ministry” node; “Ungroup «Other ministry»” opens that pool so every responder gets its own row. The cycle is set by the header’s cycle selector.',
    type: {
      I: 'Interpellation',
      K: 'Question',
      A: 'Immediate question',
      W: 'Written question',
    },
    node: {
      oral: 'Answered orally',
      other: 'Other ministry',
      unnamed: 'Unnamed ministry',
      unanswered: 'Unanswered',
      nofaction: 'Independent / other',
    },
  },
  // Interjections (§6E) — who shouts over whose speech.
  interjections: {
    title: 'Interjections',
    subtitle: 'Who shouts over whose speech? The heckling the shorthand writers recorded verbatim, drawn as a directed network: each arrow runs from the member who shouted to the one being interrupted, and its thickness is how many times.',
    count: '{n} interjections between {people} members',
    listCount: '{n} interjections',
    noResults: 'No interjections on record for this term.',
    chartCaption: 'Who interjects over whose speech: each arrow runs from the heckler to the member holding the floor.',
    clickHint: 'Click an arrow to read the interjections behind it, or a member for the ones that are theirs — the arrow in the panel turns the direction round.',
    topLabel: 'Top {n} members',
    rankLabel: 'What the chart ranks by',
    rank: {
      total: 'Total',
      made: 'Interjected',
      received: 'Was interjected at',
    },
    shownShareTotal: 'The chart shows the {n} members most involved in this cross-talk: the interjections between them are {share}% of all of them.',
    shownShareMade: 'The chart shows the {n} members who interject the most: the interjections between them are {share}% of all of them.',
    shownShareReceived: 'The chart shows the {n} members interrupted the most: the interjections between them are {share}% of all of them.',
    unattributed: 'A further {n} are written in a way that could not be pinned to a single member, and are left off the chart.',
    anyone: 'Anyone',
    pickFrom: 'Choose who interjected',
    pickTo: 'Choose who was interrupted',
    reverse: 'Reverse the direction',
    reverseNone: 'Nothing was ever shouted the other way',
    rowSpeaker: 'Heckler:',
    rowTarget: 'Interrupted:',
    close: 'Close',
    watch: 'Watch',
    zoomIn: 'Zoom in',
    zoomOut: 'Zoom out',
    resetView: 'Reset the view',
    fullscreen: 'Full screen',
    exitFullscreen: 'Leave full screen',
    made: 'Interjections made',
    received: 'Interjections received',
    dragHint: 'The chart can be zoomed and panned, and any member dragged out of the tangle.',
    methodology: 'The shorthand record puts the louder heckling in parentheses, verbatim, inside the speech it interrupted: "(Balla György: Úgy van!)". Parlamonitor lifts those out and joins the two members: the heckler by the name in the parenthesis, the other end by whoever held the floor. A name counts only when it fits exactly one member — where two members of the same House shared a name (two Tóth Istváns, say), the interjection is left unattributed rather than guessed at. The transcript reader applies the same rule when it links a heckler\'s name to their profile, so the chart and the transcript agree.',
    methodologyExclusions: 'Interjections shouted over a chairing speech are not counted: a voting block is one hours-long speech by the presiding officer in the record, so a whole afternoon of heckling would land inside it and the deputy speakers would be the most-interrupted members of the House by a wide margin — the same rule that keeps chairing out of every other representative statistic. Nor are the ones where the record notes the event but not the words ("Gulyás Gergely közbeszól."), or the words but not the heckler ("Közbeszólások a Fidesz padsoraiból: Nem!").',
    // One sitting day's interjections, in the dialog behind the day page's button.
    dayButton: 'Interjections',
    dayButtonTitle: 'Who interjected over whom on this day',
    dayTitle: 'Interjections on this day',
    dayClickHint: 'Click an arrow or a member to narrow the list to their interjections.',
    dayShownShare: 'The chart shows the {n} members most involved: the interjections between them are {share}% of the day\'s.',
    dayAll: 'All of the day\'s interjections',
    dayPerson: '{made} made, {received} received',
    dayShowAll: 'All',
    dayCycleLink: 'Interjections across the whole term',
    coverage: 'In the selected term {extracted} verbatim interjections were found, {attributed} of them attributable to a single member; {procedural} were shouted over a chairing speech.',
  },
  analyses: {
    lead: 'Computed views of the House at work: not a single speech or vote, but '
      + 'what thousands of them add up to.',
    note: 'Every analysis here is Parlamonitor\'s own calculation from the National '
      + 'Assembly\'s public data. Each page carries its methodology, so you can see '
      + 'exactly what the number measures — and what it does not.',
    needsCycle: 'This analysis only makes sense within a single term: pick one term to open it.',
    empty: 'No analyses are available in this deployment.',
    cards: {
      cohesion: {
        source: 'From the votes',
        title: 'Faction analysis',
        desc: 'How closely factions vote together, and how well each holds its own '
          + 'line — agreement matrix, cohesion bars and bloc map.',
      },
      splits: {
        source: 'From committees and votes',
        title: 'Where the governing side divided',
        desc: 'When a committee decided against the proposer, and which votes '
          + 'governing-party members did not cast as one.',
      },
      questions: {
        source: 'From the documents',
        title: 'Questions and interpellations',
        desc: 'Who asks and who answers: the path of a question from the asker\'s '
          + 'faction to the ministry that replies.',
      },
      topics: {
        source: 'From speeches and documents',
        title: 'Topics',
        desc: 'What the chamber talks about and what is put before it — by policy '
          + 'topic, year by year and faction by faction.',
      },
      interjections: {
        source: 'From the proceedings',
        title: 'Interjections',
        desc: 'Who shouts over whose speech — the heckling the record kept '
          + 'verbatim, drawn as a directed network, with the words behind '
          + 'every arrow.',
      },
      settlements: {
        source: 'From the proceedings',
        title: 'Settlements',
        desc: 'Which Hungarian settlements get named in plenary, how often and by '
          + 'whom — and which have never come up at all.',
      },
    },
  },
  votes: {
    title: 'Votes',
    subtitle: 'Roll-call and list divisions of the National Assembly.',
    cohesionLead: 'Who keeps voting together across these divisions?',
    cohesionLink: 'Faction analysis',
    searchPlaceholder: 'Search the subject or bill number…',
    period: 'Cycle',
    result: 'Result',
    count: 'votes',
    noResults: 'No matching votes.',
    all: 'All',
    date: 'Time',
    subject: 'Subject of the vote',
    votingMode: 'Voting mode',
    dateFrom: 'From',
    dateTo: 'To',
    viewOnParlament: 'View on parlament.hu',
    decidedBills: 'Bills decided',
    yes: 'Yes', no: 'No', abstain: 'Abstain',
    absent: 'Excused absent', novote: 'Did not vote', other: 'Other',
    total: 'Total', totalVotes: 'Votes cast',
    result_: 'Result',
    rollCall: 'Roll call',
    rollCallNote: "Each representative's individual vote. Click a name to open their profile.",
    noRollCall: 'No per-representative breakdown is available for this vote (e.g. a list or show-of-hands vote).',
    byFaction: 'By faction',
    againstFaction: 'against faction line',
    backToList: 'Back to votes',
    viewBill: 'View bill',
    sortDate: 'By time',
    sort: 'Sort',
    sortNewest: 'Newest first',
    sortOldest: 'Oldest first',
    sortAttendanceDesc: 'Highest attendance first',
    sortAttendanceAsc: 'Lowest attendance first',
    sortCrossDesc: 'Most cross-voting first',
    sortCrossAsc: 'Least cross-voting first',
    crossVoting: 'against faction line',
    crossVotingTitle: '{n} representatives voted against their own faction’s position — ' +
      '{pct} of the votes cast. The Assembly’s own “frakcióval szemben” figure.',
    crossVotingNote: 'The “against faction line” column is the Assembly’s own count of how ' +
      'many members voted against their faction’s position. It does not say which members — ' +
      'so none are marked as such in the roll call.',
    attendance: 'Attendance',
    attendanceTitle: 'Attendance: {present} votes cast out of {seats} seats. ' +
      '“Present, did not vote” and “excused absent” do not count as attendance.',
    clearFilters: 'Clear filters',
    remark: 'Remark',
    accepted: 'Elfogadva',
    cohesion: {
      title: 'How factions vote together — and apart',
      subtitle: 'How closely — or how differently — the factions vote across the cycle’s roll-call divisions.',
      basis: 'based on {n} roll-call votes',
      empty: 'Not enough roll-call votes in this filter for a faction analysis.',
      tab_matrix: 'Agreement matrix',
      tab_bars: 'Bars',
      tab_map: 'Faction map',
      matrixCaption: 'How often factions vote the same way — the diagonal is internal cohesion.',
      low: 'rarely together',
      high: 'often together',
      cohesion: 'Internal unity',
      cohesionBars: 'Internal cohesion',
      agreeWith: 'Agreement with {faction}',
      mapCaption: 'Proximity shows how often factions vote together.',
      mapHint: 'The axes carry no meaning — only the distance between bubbles does; bubble size is the faction size, its fill its internal cohesion.',
      size: 'Members',
      methodology: 'Agreement is the probability that two randomly chosen voting members — one from each faction — cast the same position (yes/no/abstain), averaged over the filtered roll-call votes. The diagonal is the same within one faction: its internal cohesion. Only roll-call votes count (quorum checks are excluded) and only factions with at least two members are shown. The cycle is set by the header cycle selector.',
    },
  },
  // Paragraphs carry inline links / emphasis and are rendered with v-html
  // (static, author-written markup). A literal '@' breaks the vue-i18n
  // message parser — write it as &#64;.
  // Settlements (§6D) — which places the House names, and which it never does.
  settlements: {
    title: 'Settlements',
    // The embedded map's title (§4C), per reading.
    embedTitle: 'Which places come up in Parliament?',
    embedTitleBlind: 'Settlements never mentioned in Parliament',
    intro: 'Parliament is national, but almost everything it argues about is local. '
      + 'This is which Hungarian settlements are named in plenary, how often and by '
      + 'whom — and which have never been mentioned at all.',
    scope: '{cycle}',
    unit: 'settlements',
    namedOf: 'settlements named (of {total})',
    neverNamed: 'never mentioned once',
    mentionsTotal: 'mentions',
    modeLabel: 'Map view',
    modeAll: 'What is discussed',
    modeBlind: 'Blind spots',
    mapLabel: 'Map of settlement mentions',
    mapFailed: 'The map could not be loaded.',
    mapCaveat: 'The map shows mentions in the plenary transcript for the selected '
      + 'cycle(s), not attention in any wider sense: a village can be well served '
      + 'and never named on the floor of the House. The matching is deliberately '
      + 'conservative, so every count is a lower bound.',
    noGeometry: 'No map data is available for this view.',
    legendBlind: 'no mentions',
    legendBlindOnly: 'never-mentioned settlement',
    legendScale: 'Circle size and shade both follow the number of mentions, on a '
      + 'logarithmic scale.',
    searchPlaceholder: 'Search for a settlement…',
    noResults: 'No settlement matches this filter.',
    sortBy: 'Sort:',
    sortMentions: 'By mentions',
    sortName: 'By name',
    sortElectorate: 'By electorate',
    sortFocus: 'Own-constituency share',
    sortCoverage: 'Constituency coverage',
    clearCounty: 'Clear the {county} filter',
    binsLabel: 'Map binning',
    bins: {
      points: 'Settlements',
      oevk: 'Constituencies',
      h3: 'Segments',
    },
    segmentsUnavailable: 'The segmented view is not available on this server. '
      + 'The settlement map is unaffected.',
    segmentBlindShare: 'never mentioned',
    segmentCounts: '{named} of {total} settlements mentioned',
    segmentShared: 'of which {n} are shared with another constituency',
    segmentOwn: 'has named {named} of {total} settlements in this constituency',
    legendSegmentScale: 'Each segment is an equal-area hexagon; the shade follows the '
      + 'total mentions of the settlements inside it, on a logarithmic scale.',
    legendSegmentBlind: 'The shade is the share of the segment’s settlements that were '
      + 'never mentioned. Hover a segment for the counts behind the share.',
    legendOevkScale: 'Each shape is one single-member constituency: the total mentions '
      + 'of the settlements in it, on a logarithmic scale. Constituencies hold nearly '
      + 'equal numbers of voters, but not equal areas.',
    legendOevkBlind: 'The shade is the share of the constituency’s settlements that '
      + 'were never mentioned. Hover one for the counts and its member.',
    segmentCaveat: 'A segment holds a handful of settlements and some hold only one — '
      + 'over one or two places a share is no longer a share, which is why every '
      + 'segment also reports the counts behind it.',
    oevkCaveat: 'Constituencies hold nearly equal numbers of voters but not equal '
      + 'areas: at the same number, a rural one paints far more of the map than a '
      + 'Budapest one. Five hold a single settlement and nineteen hold three or '
      + 'fewer — there, the counts behind the share are what matter.',
    oevkUnattributed: '“{names}” as a whole ({mentions} mentions) belongs to no single '
      + 'constituency — the capital spans sixteen — so no shape here includes it, '
      + 'though mentions of the individual Budapest districts are included.',
    oevkOverlap: '{settlements} settlements (Debrecen, Szeged, Pécs and the split '
      + 'Budapest districts) lie in more than one constituency. A mention names the '
      + 'place, not the part of it, so it is counted in each: {mentions} mentions '
      + 'appear more than once, and the shapes therefore do not sum to the national '
      + 'total.',
    mentionsShort: 'mentions',
    neverShort: 'never mentioned',
    blindByCounty: 'Where are the blind spots?',
    blindOfTotal: '{blind} of {total} settlements',
    methodology: 'Mentions are found by matching the National Election Office’s '
      + 'official settlement register against the transcript, handling Hungarian '
      + 'case endings and the adjectival form (Kaposváron, Kaposvárra, kaposvári). '
      + 'Procedural and chairing speeches are excluded, as they are from every '
      + 'other statistic here. Settlement names that collide with everyday words or '
      + 'personal names (Baj = “trouble”, Alap = “fund”, Varga = also an MP) count '
      + 'only with corroboration: a place-marking ending or a place word in the '
      + 'sentence, and never inside a recognised person or organisation name. Counts '
      + 'are therefore lower bounds, and a blind spot means “no mention found”, not '
      + '“provably never said”.',
    sourceNote: 'Settlement list and constituency mapping: {source}. The map points '
      + 'are OpenStreetMap’s own place nodes (ODbL), so a dot sits exactly where the '
      + 'basemap prints the name. The mentions come from the parlament.hu transcripts.',
    notFound: 'No such settlement.',
    electorate: '{n} registered voters',
    inSpeeches: 'in speeches',
    bySpeakers: 'speakers',
    between: 'First on {first}, most recently on {last}.',
    neverInScope: 'Never mentioned in the selected cycle.',
    neverExplain: 'This page is the blind spot: the settlement exists, we simply '
      + 'found no reference to it in the plenary transcript. Selecting another cycle '
      + 'may change the result.',
    ambiguousCue: 'This settlement’s name collides with an everyday word or a '
      + 'personal name, so a mention only counts when the sentence unambiguously '
      + 'speaks of a place. The number here is therefore especially conservative.',
    ambiguousSuffix: 'This settlement’s name can collide with another word, so a '
      + 'mention only counts with a place-marking ending or a place word beside it.',
    representedBy: 'Who represents it?',
    repUnknownForCycle: 'We have no record of the member for {list} in this cycle. '
      + 'An earlier cycle’s member is not shown instead: boundaries are redrawn '
      + 'between elections, so that is no longer the same territory.',
    constituencyNote: 'The single-member constituency mapping is the data of the '
      + 'election that produced the current map; boundaries are redrawn between '
      + 'elections. MPs elected from the national list represent this place too.',
    constituencyOnly: 'Constituency: {list}.',
    trendCaption: 'Mentions per year',
    whoNamedIt: 'Who mentioned it?',
    citations: 'The sentences themselves',
    watch: 'watch',
    searchFor: 'Search the transcript for “{name}”',
    repsTitle: 'Do MPs talk about their own constituency?',
    repsIntro: 'Two separate measures for every MP elected in a single-member '
      + 'constituency: how much of their place-talk is about their own seat, and how '
      + 'many of their constituency’s settlements they have ever named.',
    repsCaveat: 'This is a fact, not a league table of diligence. A minister speaks '
      + 'to the whole country, an inner-city member has no village to name, and a low '
      + 'share is not a dereliction. MPs elected from a national or county list are '
      + 'absent from this list — they have no constituency to measure against, and '
      + 'zero is not the same as “not applicable”.',
    repsFloor: 'with at least {n} settlement mentions',
    repsUnit: 'representatives',
    repsEmpty: 'No such data for this cycle.',
    repsMethodology: '“Own constituency” is the share of the MP’s settlement '
      + 'mentions that fall inside their own seat; “coverage” is the share of their '
      + 'constituency’s settlements they have ever named. The two are kept apart on '
      + 'purpose: a high share with low coverage means they talk about one of their '
      + 'towns a great deal. Budapest as a whole counts towards neither (it spans 16 '
      + 'constituencies, so it says nothing about an own seat), while its districts '
      + 'do. The seat is the one the MP actually held in that cycle.',
    colRep: 'Representative',
    colConstituency: 'Constituency',
    colFocus: 'Own seat',
    colCoverage: 'Coverage',
    colMentions: 'Mentions',
    profileTitle: 'Settlements',
    profileFocus: 'of their mentions are their own constituency',
    profileCoverage: 'of their constituency’s settlements named',
    profileNoOwn: 'No single-member constituency, so the own-constituency measures '
      + 'do not apply.',
    profileTop: 'Most-mentioned settlements',
    profileOwnTag: 'own seat',
    profileEmpty: 'Mentioned no settlement in the selected cycle.',
  },
  // Browser-tab titles on in-app navigation (lib/pageTitle.js). The Hungarian
  // copies the server's own titles (backend app/og.py); these are their English.
  pageTitle: {
    routes: {
      home: 'Speeches, votes and representatives of the Hungarian Parliament',
      about: 'About the project',
      search: 'Search the parliamentary transcripts',
      sessions: 'Parliamentary sittings and transcripts',
      representatives: 'Members of the Hungarian Parliament',
      factions: 'Factions',
      advocates: 'Nationality advocates',
      speakers: 'Other speakers',
      allSpeakers: 'Speakers',
      officials: 'Office holders',
      portfolios: 'Portfolios',
      committees: 'Committees of the National Assembly and their members',
      compare: 'Compare representatives',
      lookup: 'Who is my representative?',
      bills: 'Bills submitted and in progress',
      questionList: 'Questions and interpellations',
      documents: 'Parliamentary documents',
      votes: 'Parliamentary votes',
      analyses: 'Analyses',
      cohesion: 'Faction analysis',
      splits: 'Where the governing side divided',
      questions: 'Question analysis',
      topics: 'What is Parliament talking about?',
      interjections: 'Interjections',
      archive: 'Parliamentary archive by term',
      settlements: 'Settlements',
      settlementReps: 'Own constituency',
      notfound: 'Page not found',
    },
    role: {
      mp: 'Member of Parliament',
      advocate: 'nationality advocate',
      speaker: 'speaker',
    },
    session: 'Parliamentary sitting day – {date}',
    sessionUndated: 'Parliamentary sitting day',
    portfolio: '{name} – questions and documents',
    committee: '{name} – members and meetings',
    minutes: '{committee} – minutes',
    meeting: '{committee} – meeting',
    vote: 'Vote – {subject}',
    voteUntitled: 'Vote',
    document: 'Document',
  },
  about: {
    title: 'About the project',
    body1: '<strong>Parlamonitor</strong> is an application by K-Monitor that presents the work of the Hungarian National Assembly in a straightforward way, based on the data published on the <a href="https://www.parlament.hu/" target="_blank" rel="noopener">Assembly’s website</a>. It makes the key information on representatives, votes and tabled motions available in an easy-to-scan, searchable form, and publishes figures and analyses derived from it.',
    body2: 'The aim of the project is to bring parliamentary work closer to citizens and make it easier to follow who takes part in legislation, on what issues and how — and to encourage as many people as possible to speak up, express their views and organise around the causes that matter to them.',
    body3: 'By selectively republishing parts of the data published on the Assembly’s website, <strong>Parlamonitor</strong> helps disseminate public-interest data and make it better known, thereby contributing to a more transparent exercise of public power, and enabling journalists, researchers and interested citizens to examine national political and policy debates, and the state’s law-making activity, on the basis of factual information.',
    body4: 'The current version of the site (published in July 2026) is the result of a first, experimental phase; over the coming months we will extend it based on user feedback and with further features envisaged by K-Monitor. Feedback about the site is <a href="https://www.partimap.eu/hu/p/Parlamonitor-visszajelzes/" target="_blank" rel="noopener">welcome here</a>.',
    figyusz: 'To follow parliamentary documents by topic, use the <a href="https://figyusz.k-monitor.hu/" target="_blank" rel="noopener"><em>Figyusz!</em></a> alerting service.',
    dataTitle: 'Where the data comes from',
    dataBody1: 'The Hungarian National Assembly publishes an exemplary amount of data on representatives, parliamentary debates and votes, and the legislative process — but much of it is hard to search or analyse. K-Monitor partially republishes data published on the <a href="https://parlament.hu" target="_blank" rel="noopener">Assembly’s website</a>, or points users to it (for videos, for example). Although the Assembly commendably maintains a <a href="https://www.parlament.hu/web/guest/alkalmazasok" target="_blank" rel="noopener">Web API service</a> for developers that exposes many data types in machine-readable form, the service has significant gaps, so we do not use it as a data source in the Parlamonitor project.',
    dataBody2: 'Many of the API’s endpoints cannot return historical data. For example, according to the documentation the <strong>kepviselok, iromanyok, iromany, szoszolok, bizottsagok, bizottsag</strong> endpoints accept no cycle parameter. Beyond that, essential fields are missing from the API: one is the return of non-standalone motions, which the documentation describes as <strong>Reserved for later development</strong>. For speeches a cycle parameter can be given, but the results do not include the video URL, which is indispensable for our use. Another weakness we observed while using the API is that the <strong>iromanyok</strong> endpoint simply returns every document of the current cycle in a single XML file, with no way to filter by time. When tracking newly published reasonings, this generates needlessly large traffic on every update.',
    dataBody3: 'Because of the shortcomings listed above, we obtain the data the project needs by scraping certain content from the Assembly’s website and make it available on Parlamonitor. In our view this method of access is consistent with the terms of use of the Assembly’s website, with the freedom-of-information act, and with the rules on the re-use of public sector information. The source code of the software we built is freely available to anyone; we hope it also contributes to the further development of the Assembly’s website.',
    sourcesTitle: 'Sources and credits',
    sourcesBody1: 'A significant part of the site’s content comes from parlament.hu, the website operated by the National Assembly.',
    sourcesCrow: '<a href="https://www.linkedin.com/in/zoltanvarju/" target="_blank" rel="noopener">Zoltán Varjú</a> (<a href="https://crowintelligence.org/" target="_blank" rel="noopener">crow intelligence</a>) has been a great help in the development. Among other things, we owe him the <a href="https://saphes.readthedocs.io" target="_blank" rel="noopener">saphes</a> text-metrics library, an <a href="https://crowintelligence.org/parlamonitor-dashboard/" target="_blank" rel="noopener">experimental dashboard</a>, advice on NLP and more general development ideas.',
    sourcesBody2: 'Synchronising the transcripts with the recordings was inspired by the <a href="https://openparliament.tv/startseite/" target="_blank" rel="noopener">Open Parliament TV</a> project.',
    sourcesBody3: 'Lemmatisation for the word clouds is done by the <a href="https://huspacy.github.io/models/index_md/" target="_blank" rel="noopener">md</a> and <a href="https://huspacy.github.io/models/index_trf/" target="_blank" rel="noopener">trf</a> models of <a href="https://github.com/huspacy/huspacy" target="_blank" rel="noopener">huspacy</a>. Created by: György Orosz, Gergő Szabó, Péter Berkecz, Zsolt Szántó, Richárd Farkas',
    sourcesModelsIntro: 'The models’ sources:',
    sourcesModel1: 'UD Hungarian Szeged (Richárd Farkas, Katalin Simkó, Zsolt Szántó, Viktor Varga, Veronika Vincze (MTA-SZTE Research Group on Artificial Intelligence))',
    sourcesModel2: 'NYTK-NerKor Corpus (Eszter Simon, Noémi Vadász (Department of Language Technology and Applied Linguistics))',
    sourcesModel3: 'Szeged NER Corpus (György Szarvas, Richárd Farkas, László Felföldi, András Kocsor, János Csirik (MTA-SZTE Research Group on Artificial Intelligence))',
    sourcesModel4: 'Hungarian lg Floret vectors (Szeged AI)',
    sourcesModel5: 'huBERT base model (cased) (Dávid Márk Nemeskey (SZTAKI-HLT))',
    sourcesParlaCap: 'To categorise speeches and documents we used the <a href="https://huggingface.co/classla/ParlaCAP-Topic-Classifier" target="_blank" rel="noopener">ParlaCap</a> model, created by Taja Kuzman Pungeršek, Peter Rupnik, Daniela Širinić, Nikola Ljubešić.',
    sourcesBody4: 'When linking representatives and other entities, and when enriching their metadata, we use the data of <a href="https://www.wikidata.org/" target="_blank" rel="noopener">Wikidata</a> and <a href="https://hu.wikipedia.org/" target="_blank" rel="noopener">Wikipedia</a>.',
    sourcesBody5: 'To download videos we load the <a href="https://github.com/ffmpegwasm/ffmpeg.wasm" target="_blank" rel="noopener">ffmpeg.wasm</a> library, which we owe to <a href="https://github.com/jeromewu" target="_blank" rel="noopener">Jerome Wu</a> and which builds on the <a href="https://www.ffmpeg.org/" target="_blank" rel="noopener">FFmpeg</a> project. We also use the Liberation Sans font for the burned-in subtitles.',
    sourcesBody6: 'The map of the representative finder uses a library called <a href="https://leafletjs.com/" target="_blank" rel="noopener">Leaflet</a>, which loads the map of <a href="https://www.openstreetmap.org" target="_blank" rel="noopener">OpenStreetMap</a>. Matching individual constituencies to settlements, and their polygons, is based on data extracted from vtr.valasztas.hu.',
    sourcesBody7: 'To synchronise texts with videos we used OpenAI’s <a href="https://huggingface.co/openai/whisper-large-v3-turbo" target="_blank" rel="noopener">Whisper</a> model.',
    sourcesBody8: 'The activity chart on representatives’ pages was modelled on the similar chart in GitHub’s user profile interface.',
    sourcesBody9: 'During development we made intensive use of the LLM-based coding assistant Claude Code in order to speed up programming.',
  },
  donate: {
    title: 'Support Parlamonitor',
    description: 'Parlamonitor is a free and independent project, built and maintained by the NGO K-Monitor. If you find it useful, a small donation helps keep it running and improving.',
    amountsLabel: 'Donation amount',
    paypalButton: 'Donate with PayPal',
    moreOptionsButton: 'More ways to support',
    footer: 'Support us',
    close: 'Close',
  },
  archive: {
    title: 'Archive',
    lead: 'The complete public record of the National Assembly, term by term: sittings, representatives, committees, bills, documents and votes.',
    total: 'Total: {n}.',
    byCycle: '{name} by term',
    otherLists: 'Other lists of the {years} term',
    undated: 'Undated',
    notFound: 'There is no such list in the archive.',
    groups: { members: 'Representatives', advocates: 'Nationality advocates', speakers: 'Other speakers' },
    kinds: {
      sessions: {
        name: 'Sittings',
        title: 'Parliamentary sittings',
        lead: 'Every sitting day of the term. Each has the day\'s transcript, speech by speech.',
      },
      representatives: {
        name: 'Representatives',
        title: 'Members of the Hungarian Parliament',
        lead: 'The term\'s representatives and nationality advocates, and everyone else who spoke: ministers, state secretaries, guests.',
      },
      committees: {
        name: 'Committees',
        title: 'Committees of the National Assembly',
        lead: 'The term\'s committees. Each has its members, its meetings and the documents it discussed.',
      },
      'committee-meetings': {
        name: 'Committee minutes',
        title: 'Minutes of committee meetings',
        lead: 'The committee meetings of the term whose minutes can be read here.',
      },
      bills: {
        name: 'Bills',
        title: 'Bills',
        lead: 'Every bill submitted in the term, and what became of it.',
      },
      documents: {
        name: 'Other documents',
        title: 'Parliamentary documents',
        lead: 'Questions, interpellations, draft resolutions, reports and every other document. Bills have a list of their own.',
      },
      votes: {
        name: 'Votes',
        title: 'Parliamentary votes',
        lead: 'The votes of the National Assembly, with the result and the count (yes–no–abstain).',
      },
    },
  },
  footer: {
    aboutHeading: 'Parlamonitor',
    about: 'About us',
    contact: 'Contact',
    lastUpdate: 'Last data update',
    kmonitorHome: 'K-Monitor website',
    instagram: 'K-Monitor on Instagram',
    facebook: 'K-Monitor on Facebook',
    bluesky: 'Parlamonitor on Bluesky',
    feedback: 'Feedback',
  },
  // The coming sitting's order paper (NR-5). A plan, not a record — see the
  // Hungarian block for why every rendering names its source document.
  upcoming: {
    title: "The next sitting's agenda",
    // The same block narrowed to one day, on the page of a sitting day that has
    // not been held yet (NR-6).
    dayTitle: 'Planned agenda',
    sourceDoc: 'Order paper (PDF)',
    asOf: 'as of {at}',
    extraordinary: 'Extraordinary sitting',
    empty: 'No sitting agenda has been announced.',
    startsAt: 'Sitting starts',
    decisionsFrom: 'Decisions no earlier than',
    endsAt: 'Expected end',
    showAll: '{n} more agenda items',
    showLess: 'Show less',
    noItems: 'The agenda\'s details could not be read — the document itself opens above.',
    houseCommittee: "The House Committee's next meeting",
    documents: 'Further documents',
    flags: {
      two_thirds: 'two-thirds majority',
      four_fifths: 'four-fifths majority',
      cardinal: 'cardinal law',
      exceptional: 'exceptional procedure',
      urgent: 'urgent debate',
      derogation: 'standing-orders derogation',
      nationality: 'nationality item',
      eu: 'EU item',
      quorum: 'quorum required',
      secret_vote: 'secret ballot',
    },
  },
  // The irományok on the coming sitting's order paper, one per iromány (HOME-5).
  upcomingBills: {
    title: 'Bills on the agenda',
    groups: { vote: 'Up for a vote', debate: 'Up for debate' },
    kinds: {
      vote: 'Vote',
      finalVote: 'Final vote',
      debate: 'Debate',
      procedure: 'Procedural decision',
      other: 'Consideration',
    },
    today: 'today',
    tomorrow: 'tomorrow',
    stageAria: 'Legislative stage {n} of {total}: {label}',
    showMore: '+{n} more',
    showLess: 'Show less',
    statusTip: 'Status on its parlament.hu record: {status}',
  },
  agendaTypes: {
    opening: 'Opening', procedural: 'Procedural', regular: 'Debate', oath: 'Oath', voting: 'Voting',
    rules_of_procedure: 'Rules of procedure', questioning_of_the_government: 'Interpellation',
    qa: 'Immediate question / question', condolence: 'Commemoration',
  },
}
