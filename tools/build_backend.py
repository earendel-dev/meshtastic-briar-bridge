"""Compile the pinned official Briar core with reviewed local API overrides."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from fetch_build_tools import ROOT, digest, gradle_archive, java_home
from integrate_backend import integrate, replace_once


def main() -> None:
    """Prepare an isolated JVM-only build and produce the actual Windows backend."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', action='store_true', help='Build beside a running backend without replacing its JAR')
    parser.add_argument('--inventory', action='store_true',
                        help='Calculate resolved JVM dependency checksums for review without building a release')
    options = parser.parse_args()
    dependency_lock = ROOT / 'data/windows_backend_dependencies.json'
    if not options.inventory and not dependency_lock.is_file():
        raise ValueError('The Windows backend dependency lock has not been reviewed')
    modules = ('bramble-api', 'bramble-core', 'bramble-java', 'briar-api', 'briar-core', 'briar-headless')
    manifest = json.loads((ROOT / 'data/runtime_manifest.json').read_text())
    source = ROOT / 'work/briar-core-mirror'
    if not source.is_dir():
        subprocess.run(['git', 'clone', '--filter=blob:none', manifest['briar']['mirror'], str(source)], check=True)
        subprocess.run(['git', 'checkout', manifest['briar']['commit']], cwd=source, check=True)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip()
    if commit != manifest['briar']['commit']:
        raise ValueError('Briar source does not match the pinned upstream commit')
    jdk, gradle = java_home(), gradle_archive()
    overrides = ROOT / 'backend/overrides'
    fingerprint = hashlib.sha256(Path(__file__).read_bytes() + Path(__file__).with_name('integrate_backend.py').read_bytes() + commit.encode())
    if options.inventory:
        fingerprint.update(b'dependency-inventory')
    else:
        fingerprint.update(dependency_lock.read_bytes())
    override_files = sorted(overrides.rglob('*')) if overrides.exists() else []
    for file in override_files:
        if file.is_file():
            fingerprint.update(file.relative_to(overrides).as_posix().encode() + file.read_bytes())
    target = ROOT / 'work' / ('backend-build-' + fingerprint.hexdigest()[:12])
    if not target.exists():
        shutil.copytree(source, target, ignore=shutil.ignore_patterns(
            '.git', '.gradle', 'build', 'briar-android', 'bramble-android', 'briar-mailbox'))
        (target / 'settings.gradle').write_text("\n".join("include ':" + name + "'" for name in modules) + '\n')
        build = (target / 'build.gradle').read_text()
        build = build.replace("\t\tclasspath 'com.android.tools.build:gradle:8.13.0'\n", '')
        build = build.replace('\t\tgoogle()\n', '').replace('\t\tgoogle()\r\n', '')
        build = build.replace('\t\tmaven { url "https://jitpack.io" }\n', '')
        build = replace_once(build, "kotlin_version = '1.9.25'", "kotlin_version = '2.2.20'")
        build = replace_once(build, 'dagger_version = "2.51.1"', 'dagger_version = "2.57.2"')
        build = replace_once(build, "bouncy_castle_version = '1.82'", "bouncy_castle_version = '1.87'")
        build = replace_once(build, 'jackson_version = "2.13.4"', 'jackson_version = "2.23.0"')
        build = replace_once(build, "jsoup_version = '1.15.3'", "jsoup_version = '1.24.1'")
        build = replace_once(build, "buildscript {\n\trepositories {",
                             "buildscript {\n\trepositories {\n\t\tmavenCentral()")
        build += "\nallprojects { configurations.maybeCreate('testCompile') }\n"
        (target / 'build.gradle').write_text(build)
        wrapper = target / 'gradle/wrapper/gradle-wrapper.properties'
        wrapper.write_text('distributionBase=GRADLE_USER_HOME\ndistributionPath=wrapper/dists\n'
                           + 'distributionUrl=' + gradle.as_uri() + '\n'
                           + 'distributionSha256Sum=' + manifest['gradle']['sha256'] + '\n'
                           + 'zipStoreBase=GRADLE_USER_HOME\nzipStorePath=wrapper/dists\n')
        for file in override_files:
            if file.is_file():
                destination = target / file.relative_to(overrides)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, destination)
        integrate(target)
        locked = {} if options.inventory else json.loads(dependency_lock.read_text(encoding='utf-8'))
        if not options.inventory and (set(locked) != set(modules) or not all(locked.values())):
            raise ValueError('Incomplete Windows backend dependency lock')
        for module in modules:
            entries = ',\n'.join('        ' + repr(entry) for entry in locked.get(module, ()))
            (target / module / 'witness.gradle').write_text(
                'dependencyVerification {\n    verify = [\n' + entries + '\n    ]\n}\n',
                encoding='utf-8')
    environment = os.environ.copy()
    environment['JAVA_HOME'] = str(jdk)
    environment['GRADLE_USER_HOME'] = str(ROOT / 'work/gradle-home')
    environment['PATH'] = str(jdk / 'bin') + os.pathsep + environment.get('PATH', '')
    command = [str(jdk / 'bin/java.exe'), '-Dorg.gradle.appname=gradlew', '-classpath',
               str(target / 'gradle/wrapper/gradle-wrapper.jar'), 'org.gradle.wrapper.GradleWrapperMain',
               '--no-daemon', '--configure-on-demand', '--console=plain', '--max-workers=4', '--info',
               '-Dorg.gradle.internal.http.connectionTimeout=10000',
               '-Dorg.gradle.internal.http.socketTimeout=20000']
    if options.inventory:
        subprocess.run(command + [module + ':calculateChecksums' for module in modules],
                       cwd=target, env=environment, check=True)
        return
    subprocess.run(command + ['briar-headless:windowsJar'], cwd=target, env=environment, check=True)
    jars = list((target / 'briar-headless/build/libs').glob('*windows-x86_64.jar'))
    if len(jars) != 1:
        raise ValueError('The build did not produce one Windows Briar backend')
    destination = ROOT / ('work/staged-backend/backend.jar' if options.stage else 'vendor/briar/backend.jar')
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(jars[0], destination)
    state = dict(upstream_commit=commit, source_overrides=fingerprint.hexdigest(),
                 jar_sha256=digest(destination), java_version=manifest['java']['version'])
    report = destination.with_name('backend-build-result.json') if options.stage else ROOT / 'work/backend-build-result.json'
    report.write_text(json.dumps(state, indent=2))
    print('Backend built and hashed:', destination, flush=True)


if __name__ == '__main__':
    main()
