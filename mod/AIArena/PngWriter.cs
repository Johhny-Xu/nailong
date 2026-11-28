using System;
using System.IO;
using System.IO.Compression;

namespace AIArena
{
    /// <summary>
    /// Zero-dependency, background-thread-safe PNG encoder for RGBA32 pixel buffers.
    /// Allows AsyncGPUReadback death screenshots to encode & write PNGs off the Unity main thread
    /// with zero GPU pipeline stalls or frame hitching.
    /// </summary>
    internal static class PngWriter
    {
        private static readonly uint[] CrcTable = BuildCrcTable();

        private static uint[] BuildCrcTable()
        {
            var table = new uint[256];
            for (uint n = 0; n < 256; n++)
            {
                uint c = n;
                for (int k = 0; k < 8; k++)
                    c = (c & 1) != 0 ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
                table[n] = c;
            }
            return table;
        }

        private static uint Crc32(byte[] data, int offset, int count)
        {
            uint c = 0xFFFFFFFFu;
            int end = offset + count;
            for (int i = offset; i < end; i++)
                c = CrcTable[(c ^ data[i]) & 0xFF] ^ (c >> 8);
            return c ^ 0xFFFFFFFFu;
        }

        private static void WriteBE32(Stream s, uint v)
        {
            s.WriteByte((byte)(v >> 24));
            s.WriteByte((byte)(v >> 16));
            s.WriteByte((byte)(v >> 8));
            s.WriteByte((byte)v);
        }

        private static void WriteChunk(Stream s, string type, byte[] data)
        {
            int len = data != null ? data.Length : 0;
            WriteBE32(s, (uint)len);
            byte[] block = new byte[4 + len];
            block[0] = (byte)type[0];
            block[1] = (byte)type[1];
            block[2] = (byte)type[2];
            block[3] = (byte)type[3];
            if (len > 0) Buffer.BlockCopy(data, 0, block, 4, len);
            s.Write(block, 0, block.Length);
            WriteBE32(s, Crc32(block, 0, block.Length));
        }

        /// <summary>
        /// Saves an RGBA32 top-down (or bottom-up when flipY=true) buffer as an RGB PNG file.
        /// Strips alpha (always 255 for opaque game screenshots) for 25% smaller files & faster deflate.
        /// </summary>
        internal static void SaveRgbaPng(string path, byte[] rgba, int width, int height, bool flipY = false)
        {
            if (string.IsNullOrEmpty(path) || rgba == null || width <= 0 || height <= 0) return;
            int stride = width * 3;
            byte[] raw = new byte[height * (1 + stride)];
            for (int y = 0; y < height; y++)
            {
                int srcY = flipY ? (height - 1 - y) : y;
                int srcRow = srcY * width * 4;
                int dstRow = y * (1 + stride);
                raw[dstRow] = 0; // PNG filter type 0 (None)
                int di = dstRow + 1;
                int si = srcRow;
                for (int x = 0; x < width; x++)
                {
                    raw[di++] = rgba[si];
                    raw[di++] = rgba[si + 1];
                    raw[di++] = rgba[si + 2];
                    si += 4;
                }
            }

            // Build zlib stream (CMF=0x78, FLG=0x01 + raw deflate + Adler32)
            uint s1 = 1, s2 = 0;
            for (int i = 0; i < raw.Length; i++)
            {
                s1 = (s1 + raw[i]) % 65521u;
                s2 = (s2 + s1) % 65521u;
            }
            uint adler = (s2 << 16) | s1;

            byte[] zdata;
            using (var ms = new MemoryStream(raw.Length / 4 + 64))
            {
                ms.WriteByte(0x78);
                ms.WriteByte(0x01);
                using (var ds = new DeflateStream(ms, CompressionLevel.Fastest, leaveOpen: true))
                {
                    ds.Write(raw, 0, raw.Length);
                }
                WriteBE32(ms, adler);
                zdata = ms.ToArray();
            }

            byte[] ihdr = new byte[13];
            ihdr[0] = (byte)(width >> 24);
            ihdr[1] = (byte)(width >> 16);
            ihdr[2] = (byte)(width >> 8);
            ihdr[3] = (byte)width;
            ihdr[4] = (byte)(height >> 24);
            ihdr[5] = (byte)(height >> 16);
            ihdr[6] = (byte)(height >> 8);
            ihdr[7] = (byte)height;
            ihdr[8] = 8; // bit depth
            ihdr[9] = 2; // color type: Truecolor RGB
            ihdr[10] = 0;
            ihdr[11] = 0;
            ihdr[12] = 0;

            string dir = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            using (var fs = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.Read))
            {
                byte[] sig = { 137, 80, 78, 71, 13, 10, 26, 10 };
                fs.Write(sig, 0, sig.Length);
                WriteChunk(fs, "IHDR", ihdr);
                WriteChunk(fs, "IDAT", zdata);
                WriteChunk(fs, "IEND", null);
            }
        }
    }
}
