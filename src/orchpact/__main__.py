"""Command-line entry point for the Orchpact workflow compiler."""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

import psycopg

from .compiler import CompileError, compile_workflow
from . import flowfile_reader, flowfile_writer
from . import host_cli, model_reconciliation_cli, plugin_cli
from .store import PostgresStore
from .workflow_libraries import WorkflowLibraries, link_application, package_header


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CompileError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def read_definition(path):
    if path.suffix.lower() == '.orchflow':
        with path.open('rb') as stream:
            data = stream.read(flowfile_reader.MAX_BYTES + 1)
        if len(data) > flowfile_reader.MAX_BYTES:
            raise ValueError('OrchFlow file exceeds 2 MiB')
        return flowfile_reader.parse(data.decode('utf-8'))
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_object)


def write_new(path, text):
    # Publish a complete local file. A concurrent export cannot replace the first.
    temp = NamedTemporaryFile(dir=path.parent, mode='wb', delete=False)
    try:
        with temp:
            temp.write(text.encode('utf-8'))
            temp.flush()
            os.fsync(temp.fileno())
        os.link(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m orchpact')
    commands = parser.add_subparsers(dest='command', required=True)
    compiler = commands.add_parser('compile', help='compile an Orchpact workflow to JSON on stdout')
    compiler.add_argument('definition', type=Path)
    def library_options(command):
        group = command.add_mutually_exclusive_group()
        group.add_argument('--workspace', help='Resolve workflow libraries in this workspace')
        group.add_argument('--library', type=Path, action='append', default=[],
                           help='Resolve a versioned workflow library from this local file (repeatable)')
    library_options(compiler)
    extract = commands.add_parser('export-plugin', help='export one workflow and its private callees as a versioned library')
    extract.add_argument('definition', type=Path)
    extract.add_argument('--workflow', required=True, help='Local versioned workflow to expose')
    extract.add_argument('--package', required=True, help='Versioned workflow library ID')
    extract.add_argument('--entry', required=True, help='Public entry name')
    extract.add_argument('-o', '--output', type=Path, required=True)
    library_options(extract)
    for operation, description in [
        ('export', 'export a validated JSON workflow to a new .orchflow file'),
        ('import', 'import a validated .orchflow file into a new JSON source file'),
    ]:
        convert = commands.add_parser(operation, help=description)
        convert.add_argument('definition', type=Path)
        convert.add_argument('-o', '--output', type=Path, required=True)
        library_options(convert)
    plugin_cli.add_commands(commands)
    host_cli.add_commands(commands)
    model_reconciliation_cli.add_commands(commands)
    identities = commands.add_parser('identities', help='Register verified browser sessions to stable workspace accounts')
    identity_ops = identities.add_subparsers(dest='operation', required=True)
    link = identity_ops.add_parser('link', help='Bind a verified browser session to its durable account')
    link.add_argument('--workspace', required=True)
    link.add_argument('--reader', required=True, help='Server-issued reader:<64 lowercase hex digits>')
    link.add_argument('--principal', required=True, help='Stable account ID from the workspace operator')
    roles = commands.add_parser('roles', help='Manage trusted reviewer memberships for a workspace')
    role_ops = roles.add_subparsers(dest='operation', required=True)
    for operation in ('grant', 'revoke'):
        cmd = role_ops.add_parser(operation)
        cmd.add_argument('--workspace', required=True)
        cmd.add_argument('--actor', required=True, help='account:<principal> or another authenticated host identity')
        cmd.add_argument('--role', required=True, help='Reviewer role named in the workflow')
    options = parser.parse_args(argv)
    try:
        if options.command == 'model-calls':
            return model_reconciliation_cli.execute(options)
        if options.command == 'plugins':
            return plugin_cli.execute(options)
        if options.command == 'host':
            return host_cli.execute(options)
        if options.command in ('roles', 'identities'):
            dsn = os.getenv('ORCHPACT_DATABASE_URL') or os.getenv('ORCHPACT_DEMO_DATABASE_URL')
            if not dsn:
                raise ValueError('身份和角色管理需要受信宿主的 ORCHPACT_DATABASE_URL 或用于演练的 ORCHPACT_DEMO_DATABASE_URL。')
            store = PostgresStore(dsn)
            if options.command == 'identities':
                actor = store.link_identity(options.workspace, options.reader, options.principal)
                print(json.dumps({'operation': 'link', 'workspace': options.workspace, 'actor': actor}, ensure_ascii=False))
                return 0
            change = store.grant_role if options.operation == 'grant' else store.revoke_role
            change(options.workspace, options.actor, options.role)
            print(json.dumps({'operation': options.operation, 'workspace': options.workspace,
                              'actor': options.actor, 'role': options.role}, ensure_ascii=False))
            return 0
        if options.command in ('export', 'import'):
            extensions = ('.json', '.orchflow') if options.command == 'export' else ('.orchflow', '.json')
            if (options.definition.suffix.lower(), options.output.suffix.lower()) != extensions:
                raise ValueError(f'{options.command} expects {extensions[0]} input and {extensions[1]} output')
        if options.command == 'serve' and options.definition is None:
            return host_cli.serve(options, None, None)
        source = read_definition(options.definition)
        if 'imports' in source:
            if getattr(options, 'workspace', None):
                dsn = os.getenv('ORCHPACT_DATABASE_URL') or os.getenv('ORCHPACT_DEMO_DATABASE_URL')
                if not dsn:
                    raise ValueError('工作流库需要 ORCHPACT_DATABASE_URL 指定工作空间数据库。')
                source = WorkflowLibraries(PostgresStore(dsn), options.workspace).link(source)
            else:
                libraries = {}
                for path in getattr(options, 'library', []):
                    library = read_definition(path)
                    package, _ = package_header(library)
                    if package in libraries:
                        raise ValueError(f'duplicate local workflow library: {package}')
                    libraries[package] = library
                source = link_application(source, libraries.get)
        program = compile_workflow(source)
        if options.command == 'export-plugin':
            from .workflow_export import export_workflow_plugin
            if options.output.suffix.lower() != '.orchflow':
                raise ValueError('export-plugin expects a .orchflow output')
            library = export_workflow_plugin(source, workflow=options.workflow, package=options.package,
                                             entry=options.entry)
            write_new(options.output, flowfile_writer.render(library))
            return 0
        if options.command == 'serve':
            return host_cli.serve(options, source, program)
        if options.command == 'export':
            write_new(options.output, flowfile_writer.render(source))
            return 0
        if options.command == 'import':
            write_new(options.output, json.dumps(source, indent=2, ensure_ascii=False) + '\n')
            return 0
    except psycopg.Error as error:
        print(f'PostgreSQL: {error.diag.message_primary or type(error).__name__}', file=sys.stderr)
        return 1
    except (OSError, UnicodeError, ValueError, RecursionError) as error:
        context = getattr(options, 'definition', options.command)
        print(f'{context}: {error}', file=sys.stderr)
        return 1
    print(json.dumps(program, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
