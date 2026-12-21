# Verify a generated project master

If you generated a native WAV for a Nora project, use this optional check
before sharing the project. It catches a common mistake: packaging a new
arrangement with the previous version's audio.

    python3 -B tools/verify_generated_project_master.py \
      --nora ./nora --archive ./Clock-Study.norie

Use a build that advertises named recipes and indexed .norie import. The check
copies the archive to a fresh temporary folder, imports it, then renders the
selected .nora using the embedded master’s channels and native WAV format.
It compares the complete files, including their headers. PCM16, PCM24,
and Nora's Float32 output are supported. The original project is not edited.

Exit 0 means the cold render matched. Exit 1 means the master does not match
the selected entry on the executable you used. Exit 2 means it could not run
the check. Save the JSON receipt with a generated release example if you want
others to reproduce the result. This compares bytes, not listening quality
or ownership.

This check is explicit because a render can be expensive. It is not part of
ordinary project open, import, export, or sharing. A project can still include
an externally supplied master. That audio is a supplied copy, not evidence
that Nora rendered it from the selected entry.
