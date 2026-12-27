#!/usr/bin/osascript
-- Launched by launchd at 07:00 and 18:00 (com.drucev.newsagent.pipeline). The plist runs the
-- same command both times, so the script picks what to run by the clock:
--   07:00-17:59  the pipeline, then /newsagent:edition up to its round 1 page. That needs
--                Claude in Chrome (sync, beehiiv import), which is off by default: --chrome.
--   otherwise    the pipeline only; its stories show up in the next morning's round 1.
-- A 07:00 run that fires late, when the Mac wakes, is still a morning run. A missed 18:00 run
-- that fires before 07:00 is not.
--
-- To see the command without running it:  osascript pipeline.applescript --print [HOUR]

on commandFor(h)
  set claudeCommand to "claudeyolo '/newsagent:pipeline'"
  if h ≥ 7 and h < 18 then set claudeCommand to "claudeyolo --chrome '/newsagent:pipeline edition'"
  return "cd /Users/drucev/projects/newsagent && " & claudeCommand
end commandFor

on run argv
  set h to hours of (current date)
  if class of argv is list and (count of argv) > 0 then
    if item 1 of argv is not "--print" then error "usage: osascript pipeline.applescript [--print [HOUR]]"
    if (count of argv) > 1 then set h to (item 2 of argv) as integer
    return commandFor(h)
  end if
  set theCommand to commandFor(h)
  tell application "Terminal"
    -- Invoke the canonical slash command directly as the initial prompt to interactive
    -- claude (no -p/print mode, so it stays on the Max-covered Agent-dispatch flow).
    -- Using '/newsagent:pipeline' (not a natural-language prompt) means:
    --   * it deterministically runs the pipeline skill, not the daily-roundup skill
    --     (which interactively asks whether to send email and would block an
    --     unattended run);
    --   * that skill asks no questions, and its rate step emails the digest.
    -- Passing the prompt as an argument (vs System Events keystrokes) also means the
    -- run works even while the screen is locked.
    do script theCommand
  end tell
end run
