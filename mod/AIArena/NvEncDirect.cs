using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Zero-copy Direct3D 11 -> NVIDIA official nvEncodeAPI64.dll (v13.1) hardware H.264 encoder.
    /// Copies Unity's RenderTexture on GPU via ID3D11DeviceContext::CopyResource (inside Unity's
    /// GL.IssuePluginEvent render-thread callback for strict command ordering), submits directly
    /// to NVENC with async completion events across a 6-slot ring buffer, and drains compressed
    /// H.264 Annex-B bitstreams (~30KB/frame) on a dedicated background thread.
    /// Zero CPU pixel readback, zero 500MB/s RGBA pipe copies.
    /// </summary>
    internal sealed unsafe class NvEncDirect : IDisposable
    {
        internal const int RingSlots = 6;

        // Exact MSVC x64 compiler-verified NVENC v13.1 constants & struct sizes/offsets
        private const uint NVENCAPI_VERSION = 0x0100000D;
        private const uint NV_ENCODE_API_FUNCTION_LIST_VER = 0x7102000D;
        private const uint NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS_VER = 0x7101000D;
        private const uint NV_ENC_PRESET_CONFIG_VER = 0xF105000D;
        private const uint NV_ENC_CONFIG_VER = 0xF109000D;
        private const uint NV_ENC_INITIALIZE_PARAMS_VER = 0xF107000D;
        private const uint NV_ENC_CREATE_BITSTREAM_BUFFER_VER = 0x7101000D;
        private const uint NV_ENC_REGISTER_RESOURCE_VER = 0x7105000D;
        private const uint NV_ENC_MAP_INPUT_RESOURCE_VER = 0x7104000D;
        private const uint NV_ENC_PIC_PARAMS_VER = 0xF107000D;
        private const uint NV_ENC_LOCK_BITSTREAM_VER = 0xF102000D;
        private const uint NV_ENC_EVENT_PARAMS_VER = 0x7102000D;
        private const uint NV_ENC_CAPS_PARAM_VER = 0x7101000D;
        private const uint NV_ENC_CAPS_ASYNC_ENCODE_SUPPORT = 30;

        private const uint NV_ENC_DEVICE_TYPE_DIRECTX = 0;
        private const uint NV_ENC_BUFFER_FORMAT_ARGB = 0x01000000;
        private const uint NV_ENC_BUFFER_FORMAT_ABGR = 0x10000000;
        private const uint NV_ENC_INPUT_RESOURCE_TYPE_DIRECTX = 0;
        private const uint NV_ENC_INPUT_IMAGE = 0;
        private const uint NV_ENC_TUNING_INFO_HIGH_QUALITY = 1;
        private const uint NV_ENC_PIC_STRUCT_FRAME = 1;
        private const uint NV_ENC_PIC_FLAG_EOS = 8;
        private const uint NV_ENC_PARAMS_RC_VBR = 1;

        private static readonly Guid NV_ENC_CODEC_H264_GUID = new Guid(0x6bc82762, 0x4e63, 0x4ca4, 0xaa, 0x85, 0x1e, 0x50, 0xf3, 0x21, 0xf6, 0xbf);
        private static readonly Guid NV_ENC_PRESET_P4_GUID = new Guid(0x90a7b826, 0xdf06, 0x4862, 0xb9, 0xd2, 0xcd, 0x6d, 0x73, 0xa0, 0x86, 0x81);
        private static readonly Guid NV_ENC_H264_PROFILE_HIGH_GUID = new Guid(0xe7cbc309, 0x4f7a, 0x4b89, 0xaf, 0x2a, 0xd5, 0x37, 0xc9, 0x2b, 0xe3, 0x10);
        private static readonly Guid IID_ID3D10Multithread = new Guid(0x9B7E4E00, 0x342C, 0x4106, 0xA1, 0x9F, 0x4F, 0x27, 0x04, 0xF6, 0x89, 0xF0);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr LoadLibrary(string lpFileName);
        [DllImport("kernel32.dll", CharSet = CharSet.Ansi, SetLastError = true)]
        private static extern IntPtr GetProcAddress(IntPtr hModule, string procName);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool FreeLibrary(IntPtr hModule);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr CreateEvent(IntPtr attrs, bool manualReset, bool initialState, string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern uint WaitForSingleObject(IntPtr handle, uint ms);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr handle);

        [StructLayout(LayoutKind.Sequential)]
        private struct D3D11_TEXTURE2D_DESC
        {
            public uint Width, Height, MipLevels, ArraySize, Format;
            public uint SampleCount, SampleQuality;
            public uint Usage, BindFlags, CPUAccessFlags, MiscFlags;
        }

        // COM & NVENC delegates
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnNvEncodeAPICreateInstance(void* fnList);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnQI(IntPtr obj, ref Guid riid, out IntPtr ppv);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate uint FnRelease(IntPtr obj);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate void FnGetDevice(IntPtr res, out IntPtr ppDev);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate void FnGetDesc(IntPtr tex, out D3D11_TEXTURE2D_DESC desc);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnCreateTexture2D(IntPtr dev, ref D3D11_TEXTURE2D_DESC desc, IntPtr init, out IntPtr ppTex);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate void FnGetImmediateContext(IntPtr dev, out IntPtr ppCtx);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate void FnCopyResource(IntPtr ctx, IntPtr dst, IntPtr src);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnSetMT(IntPtr mt, int bMTProtect);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnOpenSessionEx(void* p, out IntPtr enc);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnGetCaps(IntPtr enc, Guid codec, void* capsParam, out int capsVal);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnGetPresetEx(IntPtr enc, Guid codec, Guid preset, uint tuning, void* cfg);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnInitEnc(IntPtr enc, void* p);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnCreateBs(IntPtr enc, void* p);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnDestroyBs(IntPtr enc, IntPtr bs);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnRegAsync(IntPtr enc, void* p);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnUnregAsync(IntPtr enc, void* p);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnRegRes(IntPtr enc, void* p);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnUnregRes(IntPtr enc, IntPtr h);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnMapRes(IntPtr enc, void* p);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnUnmapRes(IntPtr enc, IntPtr h);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnEncodePic(IntPtr enc, void* p);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnLockBs(IntPtr enc, void* p);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnUnlockBs(IntPtr enc, IntPtr bs);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate int FnDestroyEnc(IntPtr enc);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)] private delegate IntPtr FnGetLastErrorString(IntPtr enc);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate void RenderEventDelegate(int slotIdx);

        private static readonly RenderEventDelegate RenderCallback = OnRenderThreadEvent;
        private static readonly IntPtr RenderCallbackPtr = Marshal.GetFunctionPointerForDelegate(RenderCallback);
        private static volatile NvEncDirect activeInstance;

        private readonly int width, height, fps;
        private readonly uint nvBufferFormat;
        private readonly bool asyncMode;
        private readonly Stream outputStream;
        private readonly object nvLock = new object();
        private readonly object freeLock = new object();
        private readonly Queue<int> freeSlots = new Queue<int>();
        private readonly object flightLock = new object();
        private readonly Queue<int> inFlight = new Queue<int>();
        private readonly AutoResetEvent flightSignal = new AutoResetEvent(false);

        private IntPtr nvDll;
        private IntPtr d3dDevice;
        private IntPtr d3dContext;
        private IntPtr encoder;
        private FnCopyResource fnCopyResource;
        private FnDestroyBs fnDestroyBs;
        private FnUnregAsync fnUnregAsync;
        private FnUnregRes fnUnregRes;
        private FnMapRes fnMapRes;
        private FnUnmapRes fnUnmapRes;
        private FnEncodePic fnEncodePic;
        private FnLockBs fnLockBs;
        private FnUnlockBs fnUnlockBs;
        private FnDestroyEnc fnDestroyEnc;
        private FnGetLastErrorString fnGetErr;
        private FnRegAsync fnRegAsync;

        private readonly IntPtr[] nvTex = new IntPtr[RingSlots];
        private readonly IntPtr[] regHandle = new IntPtr[RingSlots];
        private readonly IntPtr[] bsBuffer = new IntPtr[RingSlots];
        private readonly IntPtr[] compEvent = new IntPtr[RingSlots];
        private readonly IntPtr[] mappedHandle = new IntPtr[RingSlots];
        private readonly IntPtr[] pendingUnityTex = new IntPtr[RingSlots];
        private readonly uint[] pendingFrameIdx = new uint[RingSlots];

        // Reusable scratch buffers (only touched under nvLock / on render or drain thread)
        private readonly byte[] mapBuf = new byte[1544];
        private readonly byte[] picBuf = new byte[3360];
        private readonly byte[] lockBuf = new byte[1544];
        private byte[] packetBuf = new byte[512 * 1024];

        private Thread drainThread;
        private volatile bool stopping;
        private volatile bool disposed;
        private volatile string fatalError = "";
        private int pendingRenderSubmits;
        private long submittedFrames;
        private long encodedFrames;
        private long encodedBytes;
        private double submitMsTotal;
        private double submitMsMax;

        internal bool AsyncMode => asyncMode;
        internal long SubmittedFrames => Interlocked.Read(ref submittedFrames);
        internal long EncodedFrames => Interlocked.Read(ref encodedFrames);
        internal long EncodedBytes => Interlocked.Read(ref encodedBytes);
        internal string FatalError => fatalError;
        internal int FreeSlotCount { get { lock (freeLock) return freeSlots.Count; } }
        internal int PendingRenderSubmits => Volatile.Read(ref pendingRenderSubmits);
        internal double AvgSubmitMs { get { long s = SubmittedFrames; return s > 0 ? submitMsTotal / s : 0.0; } }
        internal double MaxSubmitMs => submitMsMax;
        internal uint SourceDxgiFormat { get; private set; }

        private NvEncDirect(int width, int height, int fps, uint nvFmt, bool asyncMode, Stream outputStream)
        {
            this.width = width;
            this.height = height;
            this.fps = fps;
            this.nvBufferFormat = nvFmt;
            this.asyncMode = asyncMode;
            this.outputStream = outputStream;
        }

        private static T GetFn<T>(byte* fn, int off) where T : class
        {
            IntPtr p = *(IntPtr*)(fn + off);
            if (p == IntPtr.Zero) throw new InvalidOperationException("Null NVENC entry at offset " + off);
            return Marshal.GetDelegateForFunctionPointer<T>(p);
        }

        private static void ComRelease(ref IntPtr ptr)
        {
            if (ptr != IntPtr.Zero)
            {
                try { Marshal.GetDelegateForFunctionPointer<FnRelease>((*(IntPtr**)ptr)[2])(ptr); } catch (Exception) { }
                ptr = IntPtr.Zero;
            }
        }

        internal static bool TryCreate(
            IntPtr sampleUnityTexPtr,
            int width,
            int height,
            int fps,
            Stream h264Output,
            out NvEncDirect instance,
            out string failReason)
        {
            instance = null;
            failReason = "";
            if (sampleUnityTexPtr == IntPtr.Zero)
            {
                failReason = "Unity RenderTexture native pointer is null";
                return false;
            }
            if (SystemInfo.graphicsDeviceType != UnityEngine.Rendering.GraphicsDeviceType.Direct3D11)
            {
                failReason = "Graphics API is " + SystemInfo.graphicsDeviceType + " (Direct3D11 required)";
                return false;
            }

            IntPtr dll = LoadLibrary("nvEncodeAPI64.dll");
            if (dll == IntPtr.Zero)
            {
                failReason = "nvEncodeAPI64.dll not found";
                return false;
            }

            IntPtr pDev = IntPtr.Zero;
            IntPtr pCtx = IntPtr.Zero;
            NvEncDirect inst = null;
            try
            {
                IntPtr createProc = GetProcAddress(dll, "NvEncodeAPICreateInstance");
                if (createProc == IntPtr.Zero)
                {
                    failReason = "NvEncodeAPICreateInstance export missing";
                    FreeLibrary(dll);
                    return false;
                }
                var createApi = Marshal.GetDelegateForFunctionPointer<FnNvEncodeAPICreateInstance>(createProc);

                // Inspect Unity RenderTexture's exact DXGI format & parent D3D11 device
                IntPtr* texVtbl = *(IntPtr**)sampleUnityTexPtr;
                var getDevice = Marshal.GetDelegateForFunctionPointer<FnGetDevice>(texVtbl[3]);
                var getDesc = Marshal.GetDelegateForFunctionPointer<FnGetDesc>(texVtbl[10]);

                getDesc(sampleUnityTexPtr, out D3D11_TEXTURE2D_DESC srcDesc);
                uint targetDxgiFmt;
                uint nvFmt;
                if (srcDesc.Format == 27 || srcDesc.Format == 28 || srcDesc.Format == 29) // R8G8B8A8_*
                {
                    targetDxgiFmt = 28; // DXGI_FORMAT_R8G8B8A8_UNORM
                    nvFmt = NV_ENC_BUFFER_FORMAT_ABGR;
                }
                else if (srcDesc.Format == 87 || srcDesc.Format == 90 || srcDesc.Format == 91) // B8G8R8A8_*
                {
                    targetDxgiFmt = 87; // DXGI_FORMAT_B8G8R8A8_UNORM
                    nvFmt = NV_ENC_BUFFER_FORMAT_ARGB;
                }
                else
                {
                    failReason = "Unsupported Unity DXGI format " + srcDesc.Format;
                    FreeLibrary(dll);
                    return false;
                }

                getDevice(sampleUnityTexPtr, out pDev);
                if (pDev == IntPtr.Zero)
                {
                    failReason = "ID3D11Texture2D::GetDevice returned null";
                    FreeLibrary(dll);
                    return false;
                }

                // Enable ID3D10Multithread protection on Unity's D3D11 device (required for NVENC + Unity RenderThread)
                Guid iidMt = IID_ID3D10Multithread;
                var qi = Marshal.GetDelegateForFunctionPointer<FnQI>((*(IntPtr**)pDev)[0]);
                if (qi(pDev, ref iidMt, out IntPtr pMt) == 0 && pMt != IntPtr.Zero)
                {
                    Marshal.GetDelegateForFunctionPointer<FnSetMT>((*(IntPtr**)pMt)[5])(pMt, 1);
                    ComRelease(ref pMt);
                }

                var getImmCtx = Marshal.GetDelegateForFunctionPointer<FnGetImmediateContext>((*(IntPtr**)pDev)[40]);
                getImmCtx(pDev, out pCtx);
                if (pCtx == IntPtr.Zero)
                {
                    failReason = "ID3D11Device::GetImmediateContext returned null";
                    ComRelease(ref pDev);
                    FreeLibrary(dll);
                    return false;
                }

                byte[] fnBuf = new byte[2552];
                fixed (byte* fnPtr = fnBuf)
                {
                    *(uint*)fnPtr = NV_ENCODE_API_FUNCTION_LIST_VER;
                    int st = createApi(fnPtr);
                    if (st != 0)
                    {
                        failReason = "NvEncodeAPICreateInstance failed (" + st + ")";
                        ComRelease(ref pCtx); ComRelease(ref pDev); FreeLibrary(dll);
                        return false;
                    }

                    var openSession = GetFn<FnOpenSessionEx>(fnPtr, 240);
                    var getCaps = GetFn<FnGetCaps>(fnPtr, 64);
                    var getPresetEx = GetFn<FnGetPresetEx>(fnPtr, 320);
                    var initEnc = GetFn<FnInitEnc>(fnPtr, 96);
                    var createBs = GetFn<FnCreateBs>(fnPtr, 120);
                    var destroyBs = GetFn<FnDestroyBs>(fnPtr, 128);
                    var regAsync = GetFn<FnRegAsync>(fnPtr, 192);
                    var unregAsync = GetFn<FnUnregAsync>(fnPtr, 200);
                    var regRes = GetFn<FnRegRes>(fnPtr, 248);
                    var unregRes = GetFn<FnUnregRes>(fnPtr, 256);
                    var mapRes = GetFn<FnMapRes>(fnPtr, 208);
                    var unmapRes = GetFn<FnUnmapRes>(fnPtr, 216);
                    var encodePic = GetFn<FnEncodePic>(fnPtr, 136);
                    var lockBs = GetFn<FnLockBs>(fnPtr, 144);
                    var unlockBs = GetFn<FnUnlockBs>(fnPtr, 152);
                    var destroyEnc = GetFn<FnDestroyEnc>(fnPtr, 224);
                    var getErr = GetFn<FnGetLastErrorString>(fnPtr, 304);

                    IntPtr enc = IntPtr.Zero;
                    byte[] openBuf = new byte[1552];
                    fixed (byte* op = openBuf)
                    {
                        *(uint*)(op + 0) = NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS_VER;
                        *(uint*)(op + 4) = NV_ENC_DEVICE_TYPE_DIRECTX;
                        *(IntPtr*)(op + 8) = pDev;
                        *(uint*)(op + 24) = NVENCAPI_VERSION;
                        st = openSession(op, out enc);
                        if (st != 0 || enc == IntPtr.Zero)
                        {
                            failReason = "nvEncOpenEncodeSessionEx failed (" + st + ")";
                            ComRelease(ref pCtx); ComRelease(ref pDev); FreeLibrary(dll);
                            return false;
                        }
                    }

                    int asyncCap = 0;
                    byte[] capsBuf = new byte[256];
                    fixed (byte* cp = capsBuf)
                    {
                        *(uint*)(cp + 0) = NV_ENC_CAPS_PARAM_VER;
                        *(uint*)(cp + 4) = NV_ENC_CAPS_ASYNC_ENCODE_SUPPORT;
                        getCaps(enc, NV_ENC_CODEC_H264_GUID, cp, out asyncCap);
                    }
                    bool useAsync = asyncCap != 0;

                    byte[] presetBuf = new byte[5128];
                    byte[] cfgBuf = new byte[3584];
                    fixed (byte* pp = presetBuf)
                    fixed (byte* cp = cfgBuf)
                    {
                        *(uint*)(pp + 0) = NV_ENC_PRESET_CONFIG_VER;
                        *(uint*)(pp + 8) = NV_ENC_CONFIG_VER;
                        st = getPresetEx(enc, NV_ENC_CODEC_H264_GUID, NV_ENC_PRESET_P4_GUID, NV_ENC_TUNING_INFO_HIGH_QUALITY, pp);
                        if (st != 0)
                        {
                            failReason = "nvEncGetEncodePresetConfigEx failed (" + st + ")";
                            destroyEnc(enc); ComRelease(ref pCtx); ComRelease(ref pDev); FreeLibrary(dll);
                            return false;
                        }
                        Buffer.MemoryCopy(pp + 8, cp, 3584, 3584);

                        // High quality H.264 High profile, GOP=60 (1s keyframes), IPPP (0 B-frame delay), VBR CQ=15, 45Mbps cap, repeatSPSPPS=1
                        *(Guid*)(cp + 4) = NV_ENC_H264_PROFILE_HIGH_GUID;
                        *(uint*)(cp + 20) = (uint)fps;
                        *(int*)(cp + 24) = 1;
                        *(uint*)(cp + 40 + 4) = NV_ENC_PARAMS_RC_VBR;
                        *(uint*)(cp + 40 + 20) = 0;
                        *(uint*)(cp + 40 + 24) = 45000000;
                        *(byte*)(cp + 40 + 88) = 15;
                        *(uint*)(cp + 168) |= 0x00001000u; // h264.repeatSPSPPS

                        byte[] initBuf = new byte[1800];
                        fixed (byte* ip = initBuf)
                        {
                            *(uint*)(ip + 0) = NV_ENC_INITIALIZE_PARAMS_VER;
                            *(Guid*)(ip + 4) = NV_ENC_CODEC_H264_GUID;
                            *(Guid*)(ip + 20) = NV_ENC_PRESET_P4_GUID;
                            *(uint*)(ip + 36) = (uint)width;
                            *(uint*)(ip + 40) = (uint)height;
                            *(uint*)(ip + 44) = 16;
                            *(uint*)(ip + 48) = 9;
                            *(uint*)(ip + 52) = (uint)fps;
                            *(uint*)(ip + 56) = 1;
                            *(uint*)(ip + 60) = useAsync ? 1u : 0u;
                            *(uint*)(ip + 64) = 1u; // enablePTD
                            *(IntPtr*)(ip + 88) = (IntPtr)cp;
                            *(uint*)(ip + 96) = (uint)width;
                            *(uint*)(ip + 100) = (uint)height;
                            *(uint*)(ip + 136) = NV_ENC_TUNING_INFO_HIGH_QUALITY;
                            *(uint*)(ip + 140) = nvFmt;
                            st = initEnc(enc, ip);
                            if (st != 0)
                            {
                                IntPtr ep = getErr(enc);
                                string es = ep != IntPtr.Zero ? Marshal.PtrToStringAnsi(ep) : "";
                                failReason = "nvEncInitializeEncoder failed (" + st + " " + es + ")";
                                destroyEnc(enc); ComRelease(ref pCtx); ComRelease(ref pDev); FreeLibrary(dll);
                                return false;
                            }
                        }
                    }

                    inst = new NvEncDirect(width, height, fps, nvFmt, useAsync, h264Output)
                    {
                        nvDll = dll,
                        d3dDevice = pDev,
                        d3dContext = pCtx,
                        encoder = enc,
                        SourceDxgiFormat = srcDesc.Format,
                        fnCopyResource = Marshal.GetDelegateForFunctionPointer<FnCopyResource>((*(IntPtr**)pCtx)[47]),
                        fnDestroyBs = destroyBs,
                        fnRegAsync = regAsync,
                        fnUnregAsync = unregAsync,
                        fnUnregRes = unregRes,
                        fnMapRes = mapRes,
                        fnUnmapRes = unmapRes,
                        fnEncodePic = encodePic,
                        fnLockBs = lockBs,
                        fnUnlockBs = unlockBs,
                        fnDestroyEnc = destroyEnc,
                        fnGetErr = getErr,
                    };

                    var createTex2D = Marshal.GetDelegateForFunctionPointer<FnCreateTexture2D>((*(IntPtr**)pDev)[5]);
                    var texDesc = new D3D11_TEXTURE2D_DESC
                    {
                        Width = (uint)width,
                        Height = (uint)height,
                        MipLevels = 1,
                        ArraySize = 1,
                        Format = targetDxgiFmt,
                        SampleCount = 1,
                        SampleQuality = 0,
                        Usage = 0, // DEFAULT
                        BindFlags = 0x28, // SHADER_RESOURCE | RENDER_TARGET
                        CPUAccessFlags = 0,
                        MiscFlags = 0
                    };

                    byte[] bsBuf = new byte[776];
                    byte[] regBuf = new byte[1536];
                    byte[] evBuf = new byte[1544];
                    for (int i = 0; i < RingSlots; i++)
                    {
                        int hr = createTex2D(pDev, ref texDesc, IntPtr.Zero, out inst.nvTex[i]);
                        if (hr != 0 || inst.nvTex[i] == IntPtr.Zero)
                            throw new Exception("CreateTexture2D slot " + i + " hr=0x" + hr.ToString("X8"));

                        Array.Clear(bsBuf, 0, bsBuf.Length);
                        fixed (byte* bp = bsBuf)
                        {
                            *(uint*)bp = NV_ENC_CREATE_BITSTREAM_BUFFER_VER;
                            st = createBs(enc, bp);
                            if (st != 0) throw new Exception("CreateBitstreamBuffer slot " + i + " st=" + st);
                            inst.bsBuffer[i] = *(IntPtr*)(bp + 16);
                        }

                        Array.Clear(regBuf, 0, regBuf.Length);
                        fixed (byte* rp = regBuf)
                        {
                            *(uint*)(rp + 0) = NV_ENC_REGISTER_RESOURCE_VER;
                            *(uint*)(rp + 4) = NV_ENC_INPUT_RESOURCE_TYPE_DIRECTX;
                            *(uint*)(rp + 8) = (uint)width;
                            *(uint*)(rp + 12) = (uint)height;
                            *(IntPtr*)(rp + 24) = inst.nvTex[i];
                            *(uint*)(rp + 40) = nvFmt;
                            *(uint*)(rp + 44) = NV_ENC_INPUT_IMAGE;
                            st = regRes(enc, rp);
                            if (st != 0) throw new Exception("RegisterResource slot " + i + " st=" + st);
                            inst.regHandle[i] = *(IntPtr*)(rp + 32);
                        }

                        if (useAsync)
                        {
                            inst.compEvent[i] = CreateEvent(IntPtr.Zero, false, false, null);
                            if (inst.compEvent[i] == IntPtr.Zero)
                                throw new Exception("CreateEvent slot " + i + " failed");
                            Array.Clear(evBuf, 0, evBuf.Length);
                            fixed (byte* ep = evBuf)
                            {
                                *(uint*)ep = NV_ENC_EVENT_PARAMS_VER;
                                *(IntPtr*)(ep + 8) = inst.compEvent[i];
                                st = regAsync(enc, ep);
                                if (st != 0) throw new Exception("RegisterAsyncEvent slot " + i + " st=" + st);
                            }
                        }

                        inst.freeSlots.Enqueue(i);
                    }

                    activeInstance = inst;
                    inst.drainThread = new Thread(inst.DrainLoop)
                    {
                        IsBackground = true,
                        Priority = System.Threading.ThreadPriority.AboveNormal,
                        Name = "AI Arena NVENC drain"
                    };
                    inst.drainThread.Start();

                    instance = inst;
                    Plugin.Log.LogInfo("[nvenc] D3D11 zero-copy encoder ready: " + width + "x" + height + "@" + fps
                        + " srcDxgi=" + srcDesc.Format + " nvFmt=0x" + nvFmt.ToString("X") + " async=" + useAsync + " slots=" + RingSlots);
                    return true;
                }
            }
            catch (Exception ex)
            {
                failReason = ex.GetType().Name + ": " + ex.Message;
                if (inst != null)
                {
                    try { inst.Dispose(); } catch (Exception) { }
                }
                else
                {
                    ComRelease(ref pCtx);
                    ComRelease(ref pDev);
                    FreeLibrary(dll);
                }
                return false;
            }
        }

        internal bool TryAcquireSlot(out int slot)
        {
            if (stopping || disposed) { slot = -1; return false; }
            lock (freeLock)
            {
                if (freeSlots.Count == 0) { slot = -1; return false; }
                slot = freeSlots.Dequeue();
                return true;
            }
        }

        internal void ReleaseUnusedSlot(int slot)
        {
            if (slot < 0 || slot >= RingSlots) return;
            lock (freeLock) freeSlots.Enqueue(slot);
        }

        /// <summary>
        /// Called on Unity's Main Thread right after Unity finishes queuing rendering into scaledSlots[slot].
        /// Schedules the GPU copy + NVENC submit onto Unity's Render Thread in exact GPU command order.
        /// </summary>
        internal void ScheduleRenderThreadEncode(int slot, IntPtr unityTexPtr)
        {
            if (stopping || disposed || unityTexPtr == IntPtr.Zero)
            {
                ReleaseUnusedSlot(slot);
                return;
            }
            pendingUnityTex[slot] = unityTexPtr;
            pendingFrameIdx[slot] = (uint)Interlocked.Increment(ref submittedFrames) - 1u;
            Interlocked.Increment(ref pendingRenderSubmits);
            GL.IssuePluginEvent(RenderCallbackPtr, slot);
        }

        private static void OnRenderThreadEvent(int slot)
        {
            var inst = activeInstance;
            if (inst != null) inst.SubmitFromRenderThread(slot);
        }

        private void SubmitFromRenderThread(int slot)
        {
            try
            {
                if (disposed || stopping || slot < 0 || slot >= RingSlots)
                {
                    ReleaseUnusedSlot(slot);
                    return;
                }
                IntPtr srcTex = pendingUnityTex[slot];
                uint fIdx = pendingFrameIdx[slot];
                if (srcTex == IntPtr.Zero)
                {
                    ReleaseUnusedSlot(slot);
                    return;
                }

                long t0 = System.Diagnostics.Stopwatch.GetTimestamp();
                // 1. GPU-to-GPU copy (0.02ms, zero CPU) inside Unity's own render thread!
                fnCopyResource(d3dContext, nvTex[slot], srcTex);

                // 2. Map & submit async NVENC encode (~0.18ms, non-blocking)
                lock (nvLock)
                {
                    if (disposed) { ReleaseUnusedSlot(slot); return; }
                    Array.Clear(mapBuf, 0, mapBuf.Length);
                    fixed (byte* mp = mapBuf)
                    {
                        *(uint*)(mp + 0) = NV_ENC_MAP_INPUT_RESOURCE_VER;
                        *(IntPtr*)(mp + 16) = regHandle[slot];
                        int st = fnMapRes(encoder, mp);
                        if (st != 0)
                        {
                            fatalError = "nvEncMapInputResource failed (" + st + ")";
                            ReleaseUnusedSlot(slot);
                            return;
                        }
                        mappedHandle[slot] = *(IntPtr*)(mp + 24);
                        uint mappedFmt = *(uint*)(mp + 32);

                        Array.Clear(picBuf, 0, picBuf.Length);
                        fixed (byte* pp = picBuf)
                        {
                            *(uint*)(pp + 0) = NV_ENC_PIC_PARAMS_VER;
                            *(uint*)(pp + 4) = (uint)width;
                            *(uint*)(pp + 8) = (uint)height;
                            *(uint*)(pp + 12) = 0;
                            *(uint*)(pp + 16) = 0;
                            *(uint*)(pp + 20) = fIdx;
                            *(ulong*)(pp + 24) = fIdx;
                            *(ulong*)(pp + 32) = 1;
                            *(IntPtr*)(pp + 40) = mappedHandle[slot];
                            *(IntPtr*)(pp + 48) = bsBuffer[slot];
                            *(IntPtr*)(pp + 56) = asyncMode ? compEvent[slot] : IntPtr.Zero;
                            *(uint*)(pp + 64) = mappedFmt;
                            *(uint*)(pp + 68) = NV_ENC_PIC_STRUCT_FRAME;
                            st = fnEncodePic(encoder, pp);
                            if (st != 0)
                            {
                                fatalError = "nvEncEncodePicture failed (" + st + ")";
                                fnUnmapRes(encoder, mappedHandle[slot]);
                                mappedHandle[slot] = IntPtr.Zero;
                                ReleaseUnusedSlot(slot);
                                return;
                            }
                        }
                    }
                }

                double ms = (System.Diagnostics.Stopwatch.GetTimestamp() - t0) * 1000.0 / System.Diagnostics.Stopwatch.Frequency;
                submitMsTotal += ms;
                if (fIdx > 0 && ms > submitMsMax) submitMsMax = ms;

                lock (flightLock) inFlight.Enqueue(slot);
                flightSignal.Set();
            }
            catch (Exception ex)
            {
                fatalError = "RenderThread encode exception: " + ex.Message;
                ReleaseUnusedSlot(slot);
            }
            finally
            {
                Interlocked.Decrement(ref pendingRenderSubmits);
            }
        }

        private void DrainLoop()
        {
            try
            {
                while (true)
                {
                    int slot = -1;
                    lock (flightLock)
                    {
                        if (inFlight.Count > 0) slot = inFlight.Dequeue();
                        else if (stopping) break;
                    }
                    if (slot < 0)
                    {
                        flightSignal.WaitOne(20);
                        continue;
                    }

                    if (asyncMode && compEvent[slot] != IntPtr.Zero)
                    {
                        uint w = WaitForSingleObject(compEvent[slot], 5000);
                        if (w != 0)
                        {
                            fatalError = "NVENC completion event timeout (" + w + ")";
                        }
                    }

                    int bsSize = 0;
                    lock (nvLock)
                    {
                        if (!disposed && encoder != IntPtr.Zero)
                        {
                            Array.Clear(lockBuf, 0, lockBuf.Length);
                            fixed (byte* lp = lockBuf)
                            {
                                *(uint*)(lp + 0) = NV_ENC_LOCK_BITSTREAM_VER;
                                *(IntPtr*)(lp + 8) = bsBuffer[slot];
                                int st = fnLockBs(encoder, lp);
                                if (st == 0)
                                {
                                    IntPtr bsPtr = *(IntPtr*)(lp + 56);
                                    bsSize = (int)*(uint*)(lp + 36);
                                    if (bsSize > packetBuf.Length) packetBuf = new byte[bsSize + 65536];
                                    if (bsSize > 0 && bsPtr != IntPtr.Zero)
                                        Marshal.Copy(bsPtr, packetBuf, 0, bsSize);
                                    fnUnlockBs(encoder, bsBuffer[slot]);
                                }
                                else
                                {
                                    fatalError = "nvEncLockBitstream failed (" + st + ")";
                                }
                            }
                            if (mappedHandle[slot] != IntPtr.Zero)
                            {
                                fnUnmapRes(encoder, mappedHandle[slot]);
                                mappedHandle[slot] = IntPtr.Zero;
                            }
                        }
                    }

                    if (bsSize > 0 && fatalError.Length == 0)
                    {
                        outputStream.Write(packetBuf, 0, bsSize);
                        Interlocked.Add(ref encodedBytes, bsSize);
                        Interlocked.Increment(ref encodedFrames);
                    }

                    ReleaseUnusedSlot(slot);
                }

                // Send EOS flush once all in-flight frames are drained
                lock (nvLock)
                {
                    if (!disposed && encoder != IntPtr.Zero)
                    {
                        IntPtr eosEv = IntPtr.Zero;
                        byte[] evBuf = new byte[1544];
                        if (asyncMode)
                        {
                            eosEv = CreateEvent(IntPtr.Zero, false, false, null);
                            fixed (byte* ep = evBuf)
                            {
                                *(uint*)ep = NV_ENC_EVENT_PARAMS_VER;
                                *(IntPtr*)(ep + 8) = eosEv;
                                fnRegAsync(encoder, ep);
                            }
                        }
                        Array.Clear(picBuf, 0, picBuf.Length);
                        fixed (byte* pp = picBuf)
                        {
                            *(uint*)(pp + 0) = NV_ENC_PIC_PARAMS_VER;
                            *(uint*)(pp + 16) = NV_ENC_PIC_FLAG_EOS;
                            *(IntPtr*)(pp + 56) = eosEv;
                            fnEncodePic(encoder, pp);
                        }
                        if (eosEv != IntPtr.Zero)
                        {
                            WaitForSingleObject(eosEv, 3000);
                            fixed (byte* ep = evBuf)
                            {
                                *(uint*)ep = NV_ENC_EVENT_PARAMS_VER;
                                *(IntPtr*)(ep + 8) = eosEv;
                                fnUnregAsync(encoder, ep);
                            }
                            CloseHandle(eosEv);
                        }
                    }
                }
                try { outputStream.Flush(); } catch (Exception) { }
            }
            catch (Exception ex)
            {
                if (fatalError.Length == 0) fatalError = "NVENC drain failed: " + ex.Message;
            }
        }

        internal void FinishAndDispose()
        {
            // Wait briefly for any already-issued GL.IssuePluginEvent render callbacks to finish
            var sw = System.Diagnostics.Stopwatch.StartNew();
            while (Volatile.Read(ref pendingRenderSubmits) > 0 && sw.ElapsedMilliseconds < 2000)
                Thread.Sleep(5);

            stopping = true;
            flightSignal.Set();
            if (drainThread != null && drainThread.IsAlive)
                drainThread.Join(8000);

            Dispose();
        }

        public void Dispose()
        {
            if (disposed) return;
            stopping = true;
            flightSignal.Set();
            if (activeInstance == this) activeInstance = null;

            lock (nvLock)
            {
                if (disposed) return;
                disposed = true;
                byte[] evBuf = new byte[1544];
                for (int i = 0; i < RingSlots; i++)
                {
                    if (encoder != IntPtr.Zero)
                    {
                        if (mappedHandle[i] != IntPtr.Zero)
                        {
                            try { fnUnmapRes(encoder, mappedHandle[i]); } catch (Exception) { }
                            mappedHandle[i] = IntPtr.Zero;
                        }
                        if (compEvent[i] != IntPtr.Zero)
                        {
                            try
                            {
                                fixed (byte* ep = evBuf)
                                {
                                    *(uint*)ep = NV_ENC_EVENT_PARAMS_VER;
                                    *(IntPtr*)(ep + 8) = compEvent[i];
                                    fnUnregAsync(encoder, ep);
                                }
                            }
                            catch (Exception) { }
                            CloseHandle(compEvent[i]);
                            compEvent[i] = IntPtr.Zero;
                        }
                        if (regHandle[i] != IntPtr.Zero)
                        {
                            try { fnUnregRes(encoder, regHandle[i]); } catch (Exception) { }
                            regHandle[i] = IntPtr.Zero;
                        }
                        if (bsBuffer[i] != IntPtr.Zero)
                        {
                            try { fnDestroyBs(encoder, bsBuffer[i]); } catch (Exception) { }
                            bsBuffer[i] = IntPtr.Zero;
                        }
                    }
                    ComRelease(ref nvTex[i]);
                }
                if (encoder != IntPtr.Zero)
                {
                    try { fnDestroyEnc(encoder); } catch (Exception) { }
                    encoder = IntPtr.Zero;
                }
                ComRelease(ref d3dContext);
                ComRelease(ref d3dDevice);
                if (nvDll != IntPtr.Zero)
                {
                    try { FreeLibrary(nvDll); } catch (Exception) { }
                    nvDll = IntPtr.Zero;
                }
            }
            try { flightSignal.Dispose(); } catch (Exception) { }
        }
    }
}
