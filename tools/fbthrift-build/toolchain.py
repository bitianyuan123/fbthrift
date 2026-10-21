"""Select and check a native C/C++ toolchain before configuring dependencies."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess


def cmake_cache(work):
    path = Path(work) / "build/CMakeCache.txt"
    if not path.is_file():
        return {}
    values = {}
    for line in path.read_text().splitlines():
        match = re.match(r"([^/#][^:]*):[^=]+=(.*)$", line)
        if match:
            values[match[1]] = match[2]
    return values


def executable(name):
    found = shutil.which(str(name)) if name else None
    # Preserve clang++'s name: resolving its symlink to clang changes link behavior.
    return os.path.abspath(found) if found else None


def matching_c(cxx):
    path = Path(cxx)
    name = path.name.replace("clang++", "clang").replace("g++", "gcc")
    if name == "c++":
        name = "cc"
    if name == path.name:
        return None
    return executable(path.with_name(name))


def select_compilers(work, compiler=None, c_compiler=None):
    cache = cmake_cache(work)
    cxx = compiler or os.environ.get("CXX")
    cc = c_compiler or os.environ.get("CC")
    origin = "explicit_or_environment" if cxx or cc else "automatic"
    cached_cxx = cache.get("CMAKE_CXX_COMPILER")
    cached_cc = cache.get("CMAKE_C_COMPILER")
    if not cxx and cached_cxx:
        cxx = cached_cxx
        if origin == "automatic":
            origin = "cmake_cache"
    if not cc and cached_cc:
        cc = cached_cc
    if not cxx:
        for candidate in ("clang++-19", "clang++", "clang++-18", "clang++-17", "g++", "c++"):
            found = executable(candidate)
            if found and (cc or matching_c(found)):
                cxx = found
                break
    cxx_path = executable(cxx)
    if not cxx_path:
        raise RuntimeError(f"C++ compiler not found: {cxx or '(automatic search)'}. "
                           "Specify --compiler and --c-compiler (for example "
                           "--compiler clang++-17 --c-compiler clang-17), or CXX/CC.")
    cc_path = executable(cc) if cc else matching_c(cxx_path)
    if not cc_path:
        raise RuntimeError(f"C compiler not found: {cc or '(matching ' + cxx_path + ')'}. "
                           "Specify --c-compiler or CC; each compiler must be an executable, "
                           "not a command with flags.")
    for key, selected in (("CMAKE_CXX_COMPILER", cxx_path), ("CMAKE_C_COMPILER", cc_path)):
        cached = cache.get(key)
        if cached and (not executable(cached) or
                       os.path.realpath(executable(cached)) != os.path.realpath(selected)):
            raise RuntimeError(f"{key} differs from the existing CMake cache: "
                               f"{cached} -> {selected}. Use a new --work directory; "
                               "reuse the old deps/ with --dependency-cache. "
                               "No existing build files were changed.")
    # CMake compares the configured spelling as well as the executable. Passing
    # an equivalent symlink can still reset its cache and drop -D options.
    return {"cxx": cached_cxx or cxx_path, "cc": cached_cc or cc_path, "selection": origin}


def linker_flags(work, compiler, requested):
    if requested == "default":
        return ""
    if requested == "lld":
        return "-fuse-ld=lld"
    cache = cmake_cache(work)
    if "CMAKE_EXE_LINKER_FLAGS" in cache:
        return cache["CMAKE_EXE_LINKER_FLAGS"]
    # Ask this compiler, rather than finding an unrelated version of ld.lld.
    try:
        result = subprocess.run([compiler, "-print-prog-name=ld.lld"],
                                capture_output=True, text=True, timeout=10)
        if result.returncode == 0 and executable(result.stdout.strip()):
            return "-fuse-ld=lld"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


CXX_PROBE = r"""#include <concepts>
#include <coroutine>
#include <exception>
#include <ranges>
#include <span>
#include <thread>
#include <version>
#define STRINGIFY_(x) #x
#define STRINGIFY(x) STRINGIFY_(x)
#ifdef _GLIBCXX_RELEASE
#pragma message("stdlib: libstdc++ release=" STRINGIFY(_GLIBCXX_RELEASE))
#endif
#ifdef __GLIBCXX__
#pragma message("stdlib: __GLIBCXX__=" STRINGIFY(__GLIBCXX__))
#endif
#ifdef _LIBCPP_VERSION
#pragma message("stdlib: libc++ version=" STRINGIFY(_LIBCPP_VERSION))
#endif
static_assert(__cplusplus >= 202002L);
template <std::integral T> T twice(T value) { return value * 2; }
struct Task {
  struct promise_type {
    Task get_return_object() { return {}; }
    std::suspend_never initial_suspend() noexcept { return {}; }
    std::suspend_never final_suspend() noexcept { return {}; }
    void return_void() {}
    void unhandled_exception() { std::terminate(); }
  };
};
Task complete() { co_return; }
int main() {
  int values[] = {1, 2};
  std::span<int> data(values);
  int sum = 0;
  for (int value : data | std::views::transform(twice<int>)) sum += value;
  std::thread worker([] { complete(); });
  worker.join();
  return sum == 6 ? 0 : 1;
}
"""


def check_toolchain(work, selected, flags):
    directory = Path(work) / "toolchain-check"
    directory.mkdir(parents=True, exist_ok=True)
    report = dict(selected, linker_flags=flags, passed=False,
                  scope="Native compile and link preflight; not a full dependency build")
    report_path = directory / "result.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    for key in ("cc", "cxx"):
        try:
            version = subprocess.run([selected[key], "--version"], capture_output=True,
                                     text=True, timeout=10, check=True)
            report[key + "_version"] = version.stdout.strip()
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError(f"Cannot query {key}: {selected[key]}: {error}") from error
    cache = cmake_cache(work)
    c_flags = shlex.split(cache.get("CMAKE_C_FLAGS", os.environ.get("CFLAGS", "")))
    cxx_flags = shlex.split(cache.get("CMAKE_CXX_FLAGS", os.environ.get("CXXFLAGS", "")))
    # Match thrift_configure_target() for GNU's early C++20 implementation.
    if "clang" not in report["cxx_version"].lower() and re.search(
            r"g\+\+|gcc|Free Software Foundation", report["cxx_version"]):
        cxx_flags.append("-fcoroutines")
    try:
        for name, compiler, source, options in (
                ("c", selected["cc"], "#include <stdio.h>\nint main(void) { return puts(\"C link check\") < 0; }\n", c_flags),
                ("cxx20", selected["cxx"], CXX_PROBE, [*cxx_flags, "-std=c++20", "-pthread"])):
            path = directory / (name + (".cpp" if name == "cxx20" else ".c"))
            path.write_text(source)
            # Leave coroutine code unoptimized so the linker sees its runtime references.
            command = [compiler, *options, str(path), *shlex.split(flags), "-o", str(directory / name)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
            log = directory / (name + ".log")
            log.write_text("+ " + shlex.join(command) + "\n" + result.stdout + result.stderr)
            if result.returncode:
                raise RuntimeError(f"{name} compile/link check failed; see {log}. "
                                   "Check the compiler, C/C++ development libraries and linker. "
                                   "For an lld-specific failure, retry with --linker default.")
        report["passed"] = True
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"Toolchain check failed: {error}; see {directory}") from error
    finally:
        report_path.write_text(json.dumps(report, indent=2) + "\n")
    return report
