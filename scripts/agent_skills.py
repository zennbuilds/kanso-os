#!/usr/bin/env python3
"""Export one portable skill into coding-agent discovery directories."""
import argparse
import json
from pathlib import Path
import re
import shutil
import tempfile

import kanso_paths

SOURCE = kanso_paths.agent_skills_dir()
# Instruction packaging, not a second execution harness. Source and protocol
# contracts remain shared; no tool is launched or signed into by exporting.
PROFILES = {
    'codex': ('.agents/skills', 'https://learn.chatgpt.com/docs/build-skills'),
    'claude': ('.claude/skills', 'https://code.claude.com/docs/en/skills'),
    'cursor': ('.cursor/skills', 'https://cursor.com/docs/context/skills'),
    'antigravity': ('.agents/skills', 'https://antigravity.google/docs/skills'),
    'opencode': ('.opencode/skills', 'https://opencode.ai/docs/skills/'),
    'copilot': ('.github/skills', 'https://docs.github.com/en/copilot/concepts/agents/about-agent-skills'),
    'cline': ('.cline/skills', 'https://docs.cline.bot/customization/skills'),
    'amp': ('.agents/skills', 'https://ampcode.com/docs/customize/skills'),
    'windsurf': ('.windsurf/skills', 'https://docs.devin.ai/desktop/cascade/skills'),
    'goose': ('.agents/skills', 'https://block.github.io/trailblaze/CLI/'),
}


def validate(directory):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('Choose a real skill directory.')
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,63}', directory.name):
        raise ValueError('Use a lowercase skill directory name.')
    text = (directory / 'SKILL.md').read_text()
    if not text.startswith('---\n') or '\n---\n' not in text[4:]:
        raise ValueError('A skill needs YAML frontmatter.')
    header = text[4:].split('\n---\n', 1)[0]
    name = re.search(r'^name:\s*[\'\"]?([a-z0-9-]+)[\'\"]?\s*$', header, re.M)
    description = re.search(r'^description:\s*(.+)$', header, re.M)
    if not name or name[1] != directory.name or not description or len(description[1]) > 1024:
        raise ValueError('The skill name must match its directory and have a short description.')
    for path in directory.rglob('*'):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError('Skill exports may contain only regular files and directories.')
    return directory


def export(skill, project, profiles, source=SOURCE, dry_run=False):
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,63}', skill):
        raise ValueError('Choose a valid skill name.')
    original = validate(source / skill)
    project = Path(project).expanduser().resolve(strict=True)
    if not project.is_dir():
        raise ValueError('Choose an existing project directory.')
    paths = []
    for profile in profiles:
        if profile not in PROFILES:
            raise ValueError('Choose an available agent profile.')
        target = project / PROFILES[profile][0] / skill
        # Refuse symlinked parents even if they point back inside the project.
        cursor = target
        while cursor != project:
            if cursor.is_symlink():
                raise ValueError('Skill discovery paths must not contain symlinks.')
            cursor = cursor.parent
        if target.exists():
            raise ValueError(f'The skill destination already exists: {target}. Preserve or remove it explicitly before exporting.')
        if target not in paths:
            paths.append(target)
    if dry_run:
        return paths
    # Preflight every destination, stage complete copies, then publish. Roll back
    # only directories created by this call if a later publication fails.
    published = []
    with tempfile.TemporaryDirectory(prefix='.skill-export-', dir=project) as temporary:
        staged = Path(temporary) / skill
        shutil.copytree(original, staged)
        try:
            for target in paths:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.mkdir()
                published.append(target)
                shutil.copytree(staged, target, dirs_exist_ok=True)
        except OSError:
            for target in published:
                shutil.rmtree(target)
            raise
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('profiles')
    check = commands.add_parser('validate'); check.add_argument('skill', type=Path)
    copy = commands.add_parser('export'); copy.add_argument('skill'); copy.add_argument('project', type=Path)
    copy.add_argument('--agent', choices=tuple(PROFILES), action='append'); copy.add_argument('--all', action='store_true'); copy.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    try:
        if args.action == 'profiles':
            print(json.dumps({key: {'directory': path, 'source': url, 'validation': 'packaging; runtime discovery requires the installed tool'} for key, (path, url) in PROFILES.items()}, indent=2))
        elif args.action == 'validate':
            print(validate(args.skill))
        else:
            profiles = list(PROFILES) if args.all else args.agent
            if not profiles:
                parser.error('Choose --agent or --all.')
            print('\n'.join(str(path) for path in export(args.skill, args.project, profiles, dry_run=args.dry_run)))
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
