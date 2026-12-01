using System;
using System.IO;
using System.Reflection;
using System.Globalization;
using System.Runtime.Serialization.Formatters.Binary;
using System.Text;
using BizDraw.Core;
using BizDraw.Objects;
using BizDraw.ConfigShow;

internal static class DgusIconVpProgram
{
    private static string libraryDirectory;
    private static Assembly Resolve(object sender, ResolveEventArgs args)
    {
        string path = Path.Combine(libraryDirectory, new AssemblyName(args.Name).Name + ".dll");
        return File.Exists(path) ? Assembly.LoadFrom(path) : null;
    }
    private static ushort Hex(string value)
    {
        if (value.StartsWith("0x", StringComparison.OrdinalIgnoreCase)) value = value.Substring(2);
        return ushort.Parse(value, NumberStyles.HexNumber, CultureInfo.InvariantCulture);
    }
    private static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        try
        {
            if (args.Length != 8) throw new Exception("Expected source, work directory, DLL, X, Y, old VP, new VP and mode.");
            if (Environment.Version.Major != 2) throw new Exception("This helper requires CLR 2.0.");
            if (args[7] != "preview" && args[7] != "apply") throw new Exception("Invalid edit mode.");
            libraryDirectory = Path.GetDirectoryName(args[2]);
            AppDomain.CurrentDomain.AssemblyResolve += new ResolveEventHandler(Resolve);
            Assembly.LoadFrom(args[2]);
            DgusIconVpEditor.Run(args[0], args[1], int.Parse(args[3]), int.Parse(args[4]), Hex(args[5]), Hex(args[6]), args[7] == "apply");
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.ToString());
            return 1;
        }
    }
}

internal static class DgusIconVpEditor
{
    private static byte[] Save(Document doc)
    {
        using (MemoryStream stream = new MemoryStream())
        {
            new BinaryFormatter().Serialize(stream, doc);
            return stream.ToArray();
        }
    }
    private static Document Load(byte[] bytes, out int consumed)
    {
        using (MemoryStream stream = new MemoryStream(bytes))
        {
            Document doc = (Document)new BinaryFormatter().Deserialize(stream);
            consumed = checked((int)stream.Position);
            return doc;
        }
    }
    private static bool Equal(byte[] first, byte[] second)
    {
        if (first.Length != second.Length) return false;
        for (int i = 0; i < first.Length; i++) if (first[i] != second[i]) return false;
        return true;
    }
    private static byte[] WithTail(byte[] serialized, byte[] original, int consumed)
    {
        byte[] result = new byte[serialized.Length + original.Length - consumed];
        Array.Copy(serialized, result, serialized.Length);
        Array.Copy(original, consumed, result, serialized.Length, original.Length - consumed);
        return result;
    }
    private static IconShow Target(Document doc, int x, int y, ushort vp)
    {
        IconShow found = null;
        foreach (object item in doc.Items)
        {
            DrawRectangle draw = item as DrawRectangle;
            if (draw == null || draw.Rectangle.X != x || draw.Rectangle.Y != y) continue;
            IconShow icon = draw.ConfigObject as IconShow;
            if (icon == null || icon.Var_Point != vp) continue;
            if (found != null) throw new Exception("Target icon is not unique; no source was changed.");
            found = icon;
        }
        if (found == null) throw new Exception("Target icon with the specified coordinates and old VP was not found.");
        return found;
    }
    private static void SetVp(IconShow icon, ushort vp)
    {
        icon.VarStrPoint = vp.ToString("X4", CultureInfo.InvariantCulture);
        icon.Var_Point = vp;
    }
    public static void Run(string source, string work, int x, int y, ushort oldVp, ushort newVp, bool apply)
    {
        if (oldVp == newVp) throw new Exception("Old and new VP must differ.");
        byte[] original = File.ReadAllBytes(source);
        int consumed;
        Document doc = Load(original, out consumed);
        IconShow target = Target(doc, x, y, oldVp);
        byte[] baseline = Save(doc);
        if (baseline.Length != consumed) throw new Exception("Serialized document length differs from the original stream boundary.");
        for (int i = 0; i < consumed; i++)
            if (baseline[i] != original[i]) throw new Exception("Original document does not round-trip exactly in this environment.");
        int count = doc.Items.Count;
        SetVp(target, newVp);
        byte[] proposal = WithTail(Save(doc), original, consumed);
        int verifiedConsumed;
        Document verified = Load(proposal, out verifiedConsumed);
        IconShow verifiedTarget = Target(verified, x, y, newVp);
        if (verified.Items.Count != count || verifiedTarget.VarStrPoint != newVp.ToString("X4"))
            throw new Exception("Corrected source read-back failed.");
        SetVp(verifiedTarget, oldVp);
        if (!Equal(original, WithTail(Save(verified), original, consumed)))
            throw new Exception("Changes extend beyond the target VP properties.");
        if (original.Length != proposal.Length) throw new Exception("Unexpected file length change.");
        int differences = 0;
        for (int i = 0; i < original.Length; i++)
        {
            if (original[i] == proposal[i]) continue;
            if (differences < 8) Console.WriteLine("DIFF 0x{0:X}: {1:X2} -> {2:X2}", i, original[i], proposal[i]);
            differences++;
        }
        string proposedPath = Path.Combine(work, "corrected.tft");
        File.WriteAllBytes(proposedPath, proposal);
        if (apply)
        {
            using (FileStream stream = new FileStream(source, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
            {
                byte[] current = new byte[stream.Length];
                int read = 0;
                while (read < current.Length)
                {
                    int size = stream.Read(current, read, current.Length - read);
                    if (size <= 0) throw new Exception("Could not read the locked source file.");
                    read += size;
                }
                if (!Equal(original, current)) throw new Exception("Source changed concurrently; no changes applied.");
                File.WriteAllBytes(Path.Combine(work, "before.tft"), original);
                stream.Position = 0;
                stream.Write(proposal, 0, proposal.Length);
                stream.SetLength(proposal.Length);
                stream.Flush();
            }
            Document saved = Load(File.ReadAllBytes(source), out verifiedConsumed);
            Target(saved, x, y, newVp);
            if (!Equal(File.ReadAllBytes(source), proposal)) throw new Exception("Saved source bytes differ from the verified proposal.");
            Console.WriteLine("APPLIED=" + source);
            Console.WriteLine("BACKUP=" + Path.Combine(work, "before.tft"));
        }
        else
        {
            if (!Equal(original, File.ReadAllBytes(source))) throw new Exception("Source changed during preview.");
            Console.WriteLine("PREVIEW_ONLY: source file unchanged.");
        }
        Console.WriteLine("PASS CLR={0}; controls={1}; VP {2:X4}->{3:X4}; changed bytes={4}; preserved tail bytes={5}",
            Environment.Version, count, oldVp, newVp, differences, original.Length - consumed);
        Console.WriteLine("PASS restoring the old VP reproduces every original source byte.");
        Console.WriteLine("PROPOSAL=" + proposedPath);
        Console.WriteLine("No 13/14, image or firmware file was generated or changed.");
    }
}
