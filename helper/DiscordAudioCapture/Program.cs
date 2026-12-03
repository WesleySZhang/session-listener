// DiscordAudioCapture: captures the audio output of ONE process tree using the
// Windows Application Loopback API (Windows 10 2004+ / Windows 11) and streams
// it to stdout in a small framed binary protocol. Logs go to stderr.
//
// Usage:  DiscordAudioCapture.exe --pid <PID> [--exclude] [--rate 48000] [--channels 2]
//
// Protocol (all little-endian):
//   Stream header (once, 24 bytes):
//     char[4]  magic        = "SLH1"
//     uint32   sampleRate
//     uint16   channels
//     uint16   bitsPerSample  (always 16, signed PCM)
//     int64    qpcFrequency   (Stopwatch.Frequency, informational)
//     uint32   reserved
//   Packet (repeated, 32-byte header + payload):
//     char[4]  magic        = "SPKT"
//     uint32   frames
//     uint32   flags        (bit0 = silent, bit1 = discontinuity, bit2 = timestamp error)
//     uint32   reserved
//     int64    qpcPosition  (100 ns units, QPC time of first frame as reported by WASAPI; 0 if unavailable)
//     int64    qpcNow       (100 ns units, QPC time when the helper read the packet)
//     payload  frames * channels * 2 bytes (zeros when silent)
//
// QPC in 100 ns units == Python's time.perf_counter() * 1e7 on Windows, so the
// Python side can place every packet on the same clock as its other streams.
//
// The helper exits when stdin reaches EOF (parent died / closed the pipe),
// when it reads "q" on stdin, or on Ctrl+C.

using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;

namespace DiscordAudioCapture;

internal static class Program
{
    private const uint AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
    private const uint AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000;
    private const uint AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000;
    private const uint AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000;
    private const uint AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY = 0x1;
    private const uint AUDCLNT_BUFFERFLAGS_SILENT = 0x2;
    private const uint AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR = 0x4;

    private static volatile bool _stop;

    [MTAThread]
    private static int Main(string[] args)
    {
        int pid = -1;
        bool exclude = false;
        int rate = 48000;
        int channels = 2;
        for (int i = 0; i < args.Length; i++)
        {
            switch (args[i])
            {
                case "--pid": pid = int.Parse(args[++i]); break;
                case "--exclude": exclude = true; break;
                case "--rate": rate = int.Parse(args[++i]); break;
                case "--channels": channels = int.Parse(args[++i]); break;
                case "-h":
                case "--help":
                    Console.Error.WriteLine("Usage: DiscordAudioCapture.exe --pid <PID> [--exclude] [--rate 48000] [--channels 2]");
                    return 0;
            }
        }
        if (pid <= 0)
        {
            Log("ERROR: --pid <PID> is required");
            return 2;
        }

        Console.CancelKeyPress += (_, e) => { e.Cancel = true; _stop = true; };
        var stdinThread = new Thread(WatchStdin) { IsBackground = true, Name = "stdin-watch" };
        stdinThread.Start();

        try
        {
            return Run(pid, exclude, rate, channels);
        }
        catch (Exception ex)
        {
            Log($"ERROR: {ex.GetType().Name}: {ex.Message} (HRESULT 0x{ex.HResult:X8})");
            return 1;
        }
    }

    private static void WatchStdin()
    {
        try
        {
            using var stdin = Console.OpenStandardInput();
            var buf = new byte[64];
            while (true)
            {
                int n = stdin.Read(buf, 0, buf.Length);
                if (n <= 0) break; // EOF: parent is gone
                for (int i = 0; i < n; i++)
                    if (buf[i] == (byte)'q') { _stop = true; return; }
            }
        }
        catch { /* ignore */ }
        _stop = true;
    }

    private static void Log(string msg) => Console.Error.WriteLine($"[helper] {msg}");

    private static long QpcNow100ns()
    {
        long ts = Stopwatch.GetTimestamp();
        // Convert ticks to 100 ns without overflow.
        long freq = Stopwatch.Frequency;
        return (long)((decimal)ts * 10_000_000m / freq);
    }

    private static unsafe int Run(int pid, bool exclude, int rate, int channels)
    {
        IAudioClient client = ActivateProcessLoopback(pid, exclude);
        Log($"activated process loopback for PID {pid} ({(exclude ? "exclude" : "include")} tree)");

        var fmt = new WAVEFORMATEX
        {
            wFormatTag = 1, // WAVE_FORMAT_PCM
            nChannels = (ushort)channels,
            nSamplesPerSec = (uint)rate,
            wBitsPerSample = 16,
            nBlockAlign = (ushort)(channels * 2),
            nAvgBytesPerSec = (uint)(rate * channels * 2),
            cbSize = 0,
        };

        // GetMixFormat is not implemented for process loopback clients, so we
        // request a fixed format and let the engine convert.
        const long bufferDuration100ns = 2_000_000; // 200 ms
        client.Initialize(
            0, // AUDCLNT_SHAREMODE_SHARED
            AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK |
            AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
            bufferDuration100ns, 0, ref fmt, IntPtr.Zero);

        using var evt = new AutoResetEvent(false);
        client.SetEventHandle(evt.SafeWaitHandle.DangerousGetHandle());

        Guid iidCapture = typeof(IAudioCaptureClient).GUID;
        client.GetService(ref iidCapture, out object captureObj);
        var capture = (IAudioCaptureClient)captureObj;

        using Stream stdout = Console.OpenStandardOutput();
        int bytesPerFrame = channels * 2;

        // Stream header
        var header = new byte[24];
        WriteAscii(header, 0, "SLH1");
        BitConverter.TryWriteBytes(new Span<byte>(header, 4, 4), (uint)rate);
        BitConverter.TryWriteBytes(new Span<byte>(header, 8, 2), (ushort)channels);
        BitConverter.TryWriteBytes(new Span<byte>(header, 10, 2), (ushort)16);
        BitConverter.TryWriteBytes(new Span<byte>(header, 12, 8), Stopwatch.Frequency);
        stdout.Write(header, 0, header.Length);
        stdout.Flush();

        client.Start();
        Log($"capturing {rate} Hz, {channels} ch, 16-bit");

        var pktHeader = new byte[32];
        WriteAscii(pktHeader, 0, "SPKT");
        byte[] payload = new byte[rate * bytesPerFrame]; // 1 s, grown if needed
        long packets = 0;

        try
        {
            while (!_stop)
            {
                evt.WaitOne(100);
                while (!_stop)
                {
                    capture.GetNextPacketSize(out uint next);
                    if (next == 0) break;

                    capture.GetBuffer(out IntPtr data, out uint frames, out uint flags, out ulong _, out ulong qpcPos);
                    long qpcNow = QpcNow100ns();
                    int nbytes = (int)frames * bytesPerFrame;
                    if (payload.Length < nbytes) payload = new byte[nbytes];

                    bool silent = (flags & AUDCLNT_BUFFERFLAGS_SILENT) != 0;
                    if (silent || data == IntPtr.Zero)
                        Array.Clear(payload, 0, nbytes);
                    else
                        Marshal.Copy(data, payload, 0, nbytes);
                    capture.ReleaseBuffer(frames);

                    uint outFlags = 0;
                    if (silent) outFlags |= 1;
                    if ((flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY) != 0) outFlags |= 2;
                    if ((flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR) != 0) outFlags |= 4;

                    BitConverter.TryWriteBytes(new Span<byte>(pktHeader, 4, 4), frames);
                    BitConverter.TryWriteBytes(new Span<byte>(pktHeader, 8, 4), outFlags);
                    BitConverter.TryWriteBytes(new Span<byte>(pktHeader, 12, 4), 0u);
                    BitConverter.TryWriteBytes(new Span<byte>(pktHeader, 16, 8), (long)qpcPos);
                    BitConverter.TryWriteBytes(new Span<byte>(pktHeader, 24, 8), qpcNow);
                    stdout.Write(pktHeader, 0, pktHeader.Length);
                    stdout.Write(payload, 0, nbytes);
                    packets++;
                }
                stdout.Flush();
            }
        }
        catch (IOException)
        {
            // stdout closed by parent
        }
        finally
        {
            try { client.Stop(); } catch { }
            Marshal.ReleaseComObject(capture);
            Marshal.ReleaseComObject(client);
        }
        Log($"stopped after {packets} packets");
        return 0;
    }

    private static void WriteAscii(byte[] buf, int offset, string s)
    {
        for (int i = 0; i < s.Length; i++) buf[offset + i] = (byte)s[i];
    }

    // ---------------------------------------------------------------- activation

    private static IAudioClient ActivateProcessLoopback(int pid, bool exclude)
    {
        var p = new AUDIOCLIENT_ACTIVATION_PARAMS
        {
            ActivationType = 1, // AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
            TargetProcessId = (uint)pid,
            ProcessLoopbackMode = exclude ? 1 : 0, // 0 = INCLUDE_TARGET_PROCESS_TREE
        };
        int paramsSize = Marshal.SizeOf<AUDIOCLIENT_ACTIVATION_PARAMS>();
        IntPtr paramsPtr = Marshal.AllocHGlobal(paramsSize);
        IntPtr propPtr = Marshal.AllocHGlobal(Marshal.SizeOf<PROPVARIANT_BLOB>());
        try
        {
            Marshal.StructureToPtr(p, paramsPtr, false);
            var prop = new PROPVARIANT_BLOB
            {
                vt = 65, // VT_BLOB
                cbSize = (uint)paramsSize,
                pBlobData = paramsPtr,
            };
            Marshal.StructureToPtr(prop, propPtr, false);

            var handler = new CompletionHandler();
            Guid iid = typeof(IAudioClient).GUID;
            ActivateAudioInterfaceAsync("VAD\\Process_Loopback", ref iid, propPtr, handler, out var op);

            if (!handler.Done.WaitOne(TimeSpan.FromSeconds(10)))
                throw new TimeoutException("ActivateAudioInterfaceAsync did not complete");

            op.GetActivateResult(out int hr, out object iface);
            if (hr < 0) Marshal.ThrowExceptionForHR(hr);
            return (IAudioClient)iface;
        }
        finally
        {
            Marshal.FreeHGlobal(propPtr);
            Marshal.FreeHGlobal(paramsPtr);
        }
    }

    [DllImport("Mmdevapi.dll", ExactSpelling = true, PreserveSig = false)]
    private static extern void ActivateAudioInterfaceAsync(
        [MarshalAs(UnmanagedType.LPWStr)] string deviceInterfacePath,
        ref Guid riid,
        IntPtr activationParams,
        IActivateAudioInterfaceCompletionHandler completionHandler,
        out IActivateAudioInterfaceAsyncOperation activationOperation);

    [ComVisible(true)]
    [ClassInterface(ClassInterfaceType.None)]
    private sealed class CompletionHandler : IActivateAudioInterfaceCompletionHandler, IAgileObject
    {
        public readonly ManualResetEvent Done = new(false);
        public void ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation) => Done.Set();
    }
}

// ------------------------------------------------------------------ interop types

[StructLayout(LayoutKind.Sequential)]
internal struct AUDIOCLIENT_ACTIVATION_PARAMS
{
    public int ActivationType;
    public uint TargetProcessId;
    public int ProcessLoopbackMode;
}

[StructLayout(LayoutKind.Sequential)]
internal struct PROPVARIANT_BLOB
{
    public ushort vt;
    public ushort wReserved1;
    public ushort wReserved2;
    public ushort wReserved3;
    public uint cbSize;
    public IntPtr pBlobData;
}

[StructLayout(LayoutKind.Sequential, Pack = 2)]
internal struct WAVEFORMATEX
{
    public ushort wFormatTag;
    public ushort nChannels;
    public uint nSamplesPerSec;
    public uint nAvgBytesPerSec;
    public ushort nBlockAlign;
    public ushort wBitsPerSample;
    public ushort cbSize;
}

[ComImport, Guid("41D949AB-9862-444A-80F6-C261334DA5EB"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface IActivateAudioInterfaceCompletionHandler
{
    void ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation);
}

[ComImport, Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface IActivateAudioInterfaceAsyncOperation
{
    void GetActivateResult(out int activateResult, [MarshalAs(UnmanagedType.IUnknown)] out object activatedInterface);
}

[ComImport, Guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface IAgileObject { }

[ComImport, Guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface IAudioClient
{
    void Initialize(int shareMode, uint streamFlags, long hnsBufferDuration, long hnsPeriodicity,
                    ref WAVEFORMATEX format, IntPtr audioSessionGuid);
    void GetBufferSize(out uint bufferFrames);
    void GetStreamLatency(out long latency);
    void GetCurrentPadding(out uint padding);
    void IsFormatSupported(int shareMode, IntPtr format, out IntPtr closestMatch);
    void GetMixFormat(out IntPtr deviceFormat);
    void GetDevicePeriod(out long defaultPeriod, out long minimumPeriod);
    void Start();
    void Stop();
    void Reset();
    void SetEventHandle(IntPtr eventHandle);
    void GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object service);
}

[ComImport, Guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface IAudioCaptureClient
{
    void GetBuffer(out IntPtr data, out uint numFramesToRead, out uint flags,
                   out ulong devicePosition, out ulong qpcPosition);
    void ReleaseBuffer(uint numFramesRead);
    void GetNextPacketSize(out uint numFramesInNextPacket);
}
