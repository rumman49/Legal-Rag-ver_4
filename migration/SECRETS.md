# Secure secret transfer

Secrets live in `backend/.env` (keys: `GROQ_API_KEY`, `MYSQL_*`, plus non-secret settings and absolute paths) and in
`backend/.env.bak_before_build_full` (an old copy; treat as a secret). The manifest lists these files by name and KEY NAMES only.
Nothing in `migration/` or in any archive contains a plaintext secret.

## Procedure
1. **Preferred: do not move them. Re-issue them.**
   - Create a NEW Groq API key on the new PC (console.groq.com) and put it in the new `backend/.env`; revoke the old key afterwards.
   - Create a NEW MySQL password for the app user on the new server; the database content comes from the dump, not from the old credentials.
2. **If you must carry the file:** `backup.ps1` writes `secrets.7z` (AES-256, header encryption) from a passphrase you type.
   - Send the passphrase through a different channel than the archive (password manager share, or tell the person in conversation). Never email both.
   - Move `secrets.7z` on the same drive as the backup, then `restore.ps1` asks for the passphrase and extracts `backend\.env`.
   - Delete `secrets.7z` from the backup drive after the new PC works, and rotate the Groq key anyway.
3. `restore.ps1` rewrites only the absolute paths in `.env` (`CORPUS_DIRECTORY`, `CHROMA_PERSIST_DIRECTORY`); it never prints values.
4. The old machine's `.env` is left untouched. Do not commit `.env` (it is already git-ignored). The git remote URL contains only a username, no token.
5. After restore, check with: `python -c "from app.core.config import settings"` from `backend` (no value is printed) and run `migration/verify_migration.py`.

## Things that are NOT secrets but must still be edited on the new PC
`CORPUS_DIRECTORY`, `CHROMA_PERSIST_DIRECTORY` (absolute Windows paths), `MYSQL_HOST/PORT` if the server differs, `OLLAMA_MODEL` (when you choose a larger model).
