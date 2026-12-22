using System.Collections;
using System.Reflection;
using System.Runtime.Loader;
using System.Security.Cryptography;
using System.Text.Json;

// Runs only AVFX data constructors, the installed editor's binary reader/writer,
// and node reference initialization. It never constructs Plugin or AvfxFile,
// creates graphics resources, or contacts a running game.
string? pluginDir = null;
string? canonicalDirectory = null;
var dependencyDirs = new List<string>();
var filenames = new List<string>();
var allowTextureDecode = false;
var help = false;
var results = new List<object>();
var inputPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
var canonicalTargets = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
try {
    for (var i = 0; i < args.Length; i++) {
        string NeedValue() {
            if (++i >= args.Length) throw new ArgumentException($"{args[i - 1]} requires a value.");
            return args[i];
        }
        switch (args[i]) {
            case "--plugin-dir": pluginDir = AbsoluteDirectory(NeedValue(), "plugin directory"); break;
            case "--dependency-dir": dependencyDirs.Add(AbsoluteDirectory(NeedValue(), "dependency directory")); break;
            case "--canonicalize-output": canonicalDirectory = Path.GetFullPath(NeedValue()); break;
            case "--texture-decode": allowTextureDecode = true; break;
            case "--help": case "-h": help = true; break;
            case "--": filenames.AddRange(args.Skip(i + 1)); i = args.Length; break;
            default:
                if (args[i].StartsWith('-')) throw new ArgumentException($"Unknown option: {args[i]}");
                filenames.Add(args[i]);
                break;
        }
    }
    if (help) {
        Console.WriteLine("""
Offline installed-VFXEditor data probe (.NET 10 on Windows).

  EditorProbe --plugin-dir ABSOLUTE_DIR [--dependency-dir ABSOLUTE_DIR]...
              [--canonicalize-output DIRECTORY] [--texture-decode] FILE...

Loads only the installed editor's data constructors, reader/writer and node
reference initialization. Does not construct Plugin or AvfxFile, connect to a
running game, create graphics resources, install packages, or change inputs.

Canonical copies require a stable second write. Their destination must differ
from EVERY input path; duplicate output basenames and different existing output
contents are rejected. Canonical output is not automatically a safe game asset:
compare its leaf payloads and separately inspect native constraints.

Texture decoding is optional and must be enabled explicitly for .tex/.atex inputs.
It uses the installed editor's CPU loader and may require compatible native
libraries in its dependency directories. Other reflection schemas fail with a
diagnostic; this is not a version-independent runtime verifier.

JSON results go to standard output. Exit 0 = data operations succeeded and stable;
1 = argument, load, reference/geometry, or per-file failure; 2 = unstable second write.
First-pass chunk reordering alone does not fail: inspect identical and hash fields.
""");
        return;
    }
    if (pluginDir is null) throw new ArgumentException("--plugin-dir is required.");
    if (filenames.Count == 0) throw new ArgumentException("Provide one or more input files.");
    filenames = filenames.Select(Path.GetFullPath).ToList();
    foreach (var filename in filenames) {
        if (!File.Exists(filename)) throw new FileNotFoundException("Input file not found.", filename);
        if (!inputPaths.Add(ResolvedExistingPath(filename))) throw new ArgumentException($"Duplicate input file: {filename}");
    }
    if (canonicalDirectory is not null) {
        canonicalDirectory = ResolvedPath(canonicalDirectory);
        foreach (var filename in filenames) {
            if (Path.GetExtension(filename).ToLowerInvariant() is ".tex" or ".atex") continue;
            var target = ResolvedPath(Path.Combine(canonicalDirectory, Path.GetFileName(filename)));
            if (inputPaths.Contains(target)) throw new ArgumentException($"Canonical output would overwrite an input: {target}");
            if (!canonicalTargets.Add(target)) throw new ArgumentException($"Duplicate canonical output basename: {target}");
        }
    }
}
catch (Exception e) {
    Console.WriteLine(JsonSerializer.Serialize(new[] { new { success = false, stage = "arguments", error = e.Message } }, new JsonSerializerOptions { WriteIndented = true }));
    Environment.ExitCode = 1;
    return;
}
var searchDirs = new[] { pluginDir! }.Concat(dependencyDirs).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
AssemblyLoadContext.Default.Resolving += (context, name) => {
    foreach (var dir in searchDirs) {
        var candidate = Path.Combine(dir, name.Name + ".dll");
        if (File.Exists(candidate)) return context.LoadFromAssemblyPath(candidate);
    }
    return null;
};
var exitCode = 0;
try {
    var pluginAssembly = Path.Combine(pluginDir, "VFXEditorCN.dll");
    if (!File.Exists(pluginAssembly)) pluginAssembly = Path.Combine(pluginDir, "VFXEditor.dll");
    if (!File.Exists(pluginAssembly)) throw new FileNotFoundException("No VFXEditorCN.dll or VFXEditor.dll in plugin directory.", pluginAssembly);
    var assembly = AssemblyLoadContext.Default.LoadFromAssemblyPath(pluginAssembly);
    var mainType = RequireType(assembly, "VfxEditor.AvfxFormat.AvfxMain");
    var fromStream = RequireMethod(mainType, "FromStream", BindingFlags.Public | BindingFlags.Static);
    var write = RequireMethod(mainType, "Write", BindingFlags.Public | BindingFlags.Instance);
    foreach (var filename in filenames) {
        try {
            var bytes = File.ReadAllBytes(filename);
            if (Path.GetExtension(filename).ToLowerInvariant() is ".atex" or ".tex") {
                if (!allowTextureDecode) throw new InvalidOperationException("Texture input requires explicit --texture-decode.");
                var texType = RequireType(assembly, "VfxEditor.Formats.TextureFormat.TextureDataFile");
                var texture = RequireMethod(texType, "LoadFromLocal", BindingFlags.Public | BindingFlags.Static).Invoke(null, new object[] { filename })!;
                var header = texType.GetProperty("Header")!.GetValue(texture)!;
                var headerType = header.GetType();
                var layers = (IList)texType.GetProperty("Layers")!.GetValue(texture)!;
                var pixels = (byte[])layers[0]!;
                results.Add(new {
                    path = Path.GetFullPath(filename),
                    success = true,
                    reader = $"{assembly.GetName().Name} {assembly.GetName().Version} from {pluginDir}: TextureDataFile.LoadFromLocal / CPU decode",
                    originalLength = bytes.Length,
                    width = headerType.GetField("Width")!.GetValue(header),
                    height = headerType.GetField("Height")!.GetValue(header),
                    mips = headerType.GetField("MipLevelsCount")!.GetValue(header),
                    format = headerType.GetField("Format")!.GetValue(header)!.ToString(),
                    decodedRgbaLayers = layers.Count,
                    decodedRgbaBytes = pixels.Length,
                    decodedFirstPixelRgba = pixels.Take(4).Select(v => (int)v).ToArray(),
                    decodedRgbaSha256 = Convert.ToHexString(SHA256.HashData(pixels)),
                    originalSha256 = Convert.ToHexString(SHA256.HashData(bytes)),
                });
                (texType.GetField("ScratchImage", BindingFlags.NonPublic | BindingFlags.Instance)?.GetValue(texture) as IDisposable)?.Dispose();
                continue;
            }
            var main = ReadMain(bytes, fromStream, mainType);
            var counts = new Dictionary<string, int>();
            foreach (var name in new[] { "Schedulers", "Timelines", "Emitters", "Particles", "Effectors", "Binders", "Textures", "Models" }) {
                counts[name] = ((ICollection)mainType.GetField(name)!.GetValue(main)!).Count;
            }
            var nodeDiagnostics = DescribeNodes(main, mainType);
            var modelDiagnostics = DescribeModels(main, mainType);
            var soundDiagnostics = new List<object>();
            var emitters = (IList)mainType.GetField("Emitters")!.GetValue(main)!;
            for (var ei = 0; ei < emitters.Count; ei++) {
                var sound = GetMember(emitters[ei]!, "Sound")!;
                soundDiagnostics.Add(new {
                    emitterIndex = ei,
                    assigned = (bool)sound.GetType().GetMethod("IsAssigned")!.Invoke(sound, null)!,
                    value = GetMember(sound, "Value"),
                });
            }
            var rewritten = WriteMain(main, write);
            var secondMain = ReadMain(rewritten, fromStream, mainType);
            var secondRewritten = WriteMain(secondMain, write);
            var secondPassIdentical = rewritten.AsSpan().SequenceEqual(secondRewritten);
            string? canonicalPath = null;
            if (canonicalDirectory is not null) {
                if (!secondPassIdentical) throw new InvalidDataException("Editor writer did not stabilize on its second pass; canonical output was not written.");
                canonicalPath = ResolvedPath(Path.Combine(canonicalDirectory, Path.GetFileName(filename)));
                if (inputPaths.Contains(canonicalPath))
                    throw new InvalidOperationException("Canonical output would overwrite an input. Choose a separate directory.");
                if (File.Exists(canonicalPath)) {
                    if (!File.ReadAllBytes(canonicalPath).AsSpan().SequenceEqual(rewritten))
                        throw new IOException("Canonical destination already exists with different contents; choose a new output directory.");
                }
                else {
                    Directory.CreateDirectory(canonicalDirectory);
                    using var copy = new FileStream(canonicalPath, FileMode.CreateNew, FileAccess.Write);
                    copy.Write(rewritten);
                }
            }
            var firstDifference = -1;
            for (var i = 0; i < Math.Min(bytes.Length, rewritten.Length); i++) {
                if (bytes[i] != rewritten[i]) { firstDifference = i; break; }
            }
            if (firstDifference < 0 && bytes.Length != rewritten.Length) firstDifference = Math.Min(bytes.Length, rewritten.Length);
            results.Add(new {
                path = Path.GetFullPath(filename),
                success = true,
                reader = $"{assembly.GetName().Name} {assembly.GetName().Version} from {pluginDir}: AvfxMain.FromStream(null)",
                originalLength = bytes.Length,
                rewrittenLength = rewritten.Length,
                nodeCounts = counts,
                nodeDiagnostics,
                modelDiagnostics,
                soundDiagnostics,
                identical = bytes.AsSpan().SequenceEqual(rewritten),
                firstDifference,
                canonicalPath,
                secondPassIdentical,
                secondPassLength = secondRewritten.Length,
                originalSha256 = Convert.ToHexString(SHA256.HashData(bytes)),
                rewrittenSha256 = Convert.ToHexString(SHA256.HashData(rewritten)),
                secondPassSha256 = Convert.ToHexString(SHA256.HashData(secondRewritten)),
            });
            if (!secondPassIdentical) exitCode = Math.Max(exitCode, 2);
            if (nodeDiagnostics.Any(n => Convert.ToInt32(GetMember(n, "danglingReferenceCount")) > 0)
                || modelDiagnostics.Any(n => ((ICollection)GetMember(n, "invalidTriangleIndices")!).Count > 0))
                exitCode = Math.Max(exitCode, 1);
        }
        catch (Exception e) { exitCode = 1; results.Add(new { path = filename, success = false, error = Unwrap(e).ToString() }); }
    }
}
catch (Exception e) { exitCode = 1; results.Add(new { success = false, error = Unwrap(e).ToString() }); }
Console.WriteLine(JsonSerializer.Serialize(results, new JsonSerializerOptions { WriteIndented = true }));
Environment.ExitCode = exitCode;

static object ReadMain(byte[] bytes, MethodInfo fromStream, Type mainType) {
    using var reader = new BinaryReader(new MemoryStream(bytes));
    var main = fromStream.Invoke(null, new object?[] { null, reader })!;
    var groups = mainType.GetField("NodeGroupSet")!.GetValue(main)!;
    groups.GetType().GetMethod("Initialize")!.Invoke(groups, null);
    return main;
}

static byte[] WriteMain(object main, MethodInfo write) {
    using var output = new MemoryStream();
    using var writer = new BinaryWriter(output);
    write.Invoke(main, new object[] { writer });
    writer.Flush();
    return output.ToArray();
}

static List<object> DescribeNodes(object main, Type mainType) {
    var nodes = new List<object>();
    foreach (var groupName in new[] { "Schedulers", "Timelines", "Emitters", "Particles", "Effectors", "Binders", "Textures", "Models" }) {
        var list = (IList)mainType.GetField(groupName)!.GetValue(main)!;
        for (var nodeIdx = 0; nodeIdx < list.Count; nodeIdx++) {
            var node = list[nodeIdx]!;
            var nodeType = node.GetType();
            var children = (ICollection)nodeType.GetField("ChildNodes")!.GetValue(node)!;
            var selectors = (IList)nodeType.GetField("Selectors")!.GetValue(node)!;
            var references = new List<object>();
            var danglingCount = 0;
            foreach (var selector in selectors) {
                var selectorType = selector!.GetType();
                var literal = selectorType.GetField("Literal")?.GetValue(selector);
                if (literal is null) continue;
                var assigned = (bool)literal.GetType().GetMethod("IsAssigned")!.Invoke(literal, null)!;
                var group = selectorType.GetField("Group")!.GetValue(selector)!;
                var groupCount = ((ICollection)group.GetType().GetField("Items")!.GetValue(group)!).Count;
                var selected = selectorType.GetField("Selected")!.GetValue(selector);
                var literalValue = selected is IList ? null : GetMember(literal, "Value");
                int[] indices;
                bool isList = selected is IList;
                if (isList) {
                    var values = (IEnumerable)literal.GetType().GetMethod("GetItems")!.Invoke(literal, null)!;
                    indices = values.Cast<object>().Select(Convert.ToInt32).ToArray();
                }
                else indices = [Convert.ToInt32(literalValue)];
                var resolved = selected is IList selectedList
                    ? selectedList.Cast<object?>().Where(item => item is not null).Select(item => NodeIndex(item!)).ToArray()
                    : selected is null ? [] : new[] { NodeIndex(selected) };
                var sentinel = isList ? 255 : -1;
                // Scalar negative indices include engine values such as binder -2.
                // They do not reference an entry of the target node group.
                var invalid = assigned ? indices.Where(idx => idx != sentinel && idx >= 0 && idx >= groupCount).ToArray() : [];
                var unresolved = assigned ? indices.Where(idx => idx != sentinel && idx >= 0 && idx < groupCount && !resolved.Contains(idx)).ToArray() : [];
                danglingCount += invalid.Length + unresolved.Length;
                references.Add(new {
                    name = selectorType.GetField("Name")?.GetValue(selector)?.ToString(),
                    targetNodeType = group.GetType().GetGenericArguments().FirstOrDefault()?.Name,
                    assigned,
                    indices,
                    targetGroupCount = groupCount,
                    resolvedIndices = resolved,
                    danglingIndices = invalid,
                    unresolvedInRangeIndices = unresolved,
                    specialIndices = indices.Where(idx => idx < 0).ToArray(),
                });
            }
            nodes.Add(new {
                group = groupName,
                index = nodeIdx,
                resolvedChildCount = children.Count,
                selectorCount = selectors.Count,
                danglingReferenceCount = danglingCount,
                references,
            });
        }
    }
    return nodes;
}

static List<object> DescribeModels(object main, Type mainType) {
    var ret = new List<object>();
    var list = (IList)mainType.GetField("Models")!.GetValue(main)!;
    for (var idx = 0; idx < list.Count; idx++) {
        var model = list[idx]!;
        var vertices = (IList)GetMember(GetMember(model, "Vertexes")!, "Vertexes")!;
        var triangles = (IList)GetMember(GetMember(model, "Indexes")!, "Indexes")!;
        var invalidIndices = new List<int>();
        foreach (var triangle in triangles) {
            foreach (var component in new[] { "I1", "I2", "I3" }) {
                var vertexIdx = Convert.ToInt32(GetMember(triangle!, component));
                if (vertexIdx < 0 || vertexIdx >= vertices.Count) invalidIndices.Add(vertexIdx);
            }
        }
        ret.Add(new {
            index = idx,
            drawVertices = vertices.Count,
            triangles = triangles.Count,
            triangleIndices = triangles.Count * 3,
            emitVertices = ((ICollection)GetMember(model, "AllEmitVertexes")!).Count,
            emitVertexNumbers = ((ICollection)GetMember(model, "AllVertexNumbers")!).Count,
            invalidTriangleIndices = invalidIndices,
        });
    }
    return ret;
}

static int NodeIndex(object node) => Convert.ToInt32(node.GetType().GetMethod("GetIdx")!.Invoke(node, null));

static object? GetMember(object obj, string name) {
    var field = obj.GetType().GetField(name);
    if (field is not null) return field.GetValue(obj);
    var property = obj.GetType().GetProperty(name);
    if (property is not null) return property.GetValue(obj);
    throw new MissingMemberException($"Unsupported installed-editor schema: {obj.GetType().FullName}.{name}");
}

static Exception Unwrap(Exception e) {
    while (e is TargetInvocationException && e.InnerException is not null) e = e.InnerException;
    return e;
}


static Type RequireType(Assembly assembly, string name) => assembly.GetType(name)
    ?? throw new TypeLoadException($"Unsupported installed-editor schema: missing {name} in {assembly.GetName().Name}.");

static MethodInfo RequireMethod(Type type, string name, BindingFlags flags) => type.GetMethod(name, flags)
    ?? throw new MissingMethodException($"Unsupported installed-editor schema: {type.FullName}.{name}");

static string AbsoluteDirectory(string path, string label) {
    if (!Path.IsPathFullyQualified(path)) throw new ArgumentException($"{label} must be an absolute path: {path}");
    var full = Path.GetFullPath(path);
    if (!Directory.Exists(full)) throw new DirectoryNotFoundException($"{label} does not exist: {full}");
    return ResolvedExistingPath(full);
}

// Resolve links in every existing ancestor as well as the final file. This
// prevents output paths routed through junctions/symlinks from aliasing inputs.
static string ResolvedPath(string path) {
    var full = Path.GetFullPath(path);
    var root = Path.GetPathRoot(full)!;
    var current = root;
    foreach (var part in full[root.Length..].Split(Path.DirectorySeparatorChar, StringSplitOptions.RemoveEmptyEntries)) {
        current = Path.Combine(current, part);
        FileSystemInfo? info = Directory.Exists(current) ? new DirectoryInfo(current) : File.Exists(current) ? new FileInfo(current) : null;
        if (info is not null && (info.Attributes & FileAttributes.ReparsePoint) != 0) {
            var target = info.ResolveLinkTarget(true) ?? throw new IOException($"Cannot resolve link target: {current}");
            current = target.FullName;
        }
    }
    return Path.GetFullPath(current);
}

static string ResolvedExistingPath(string path) => ResolvedPath(path);
