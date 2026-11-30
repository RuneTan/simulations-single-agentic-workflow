"""Pack or execute a reviewed native-card bundle without starting an agent."""
import argparse
import json
from pathlib import Path

from nsbi_agent.workflow.compute_bundle import pack_bundle, run_bundle


def main():
    """Package reviewed cards or run a digest-matched bundle offline without an agent."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    pack = commands.add_parser('pack')
    pack.add_argument('--task-dir', required=True, type=Path)
    run = commands.add_parser('run')
    run.add_argument('--bundle', required=True, type=Path)
    run.add_argument('--expected-bundle-sha256', required=True)
    run.add_argument('--scratch', type=Path)
    run.add_argument('--cores', type=int, default=2)
    for command in (pack, run):
        command.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'pack':
            print(pack_bundle(args.task_dir, args.output))
        else:
            print(json.dumps(run_bundle(args.bundle, args.output, cores=args.cores, scratch=args.scratch,
                                        expected_bundle_sha256=args.expected_bundle_sha256), indent=2))
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
