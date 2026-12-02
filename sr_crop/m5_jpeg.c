/* ARM/Linux file-to-file runtime for the trained 2x SESR-M5 RGB graph. */
#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <math.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#ifdef _WIN32
#include <io.h>
#define sync_file(f) _commit(_fileno(f))
#define file_binary O_BINARY
#define close_file _close
#else
#include <unistd.h>
#define sync_file(f) fsync(fileno(f))
#define file_binary 0
#define close_file close
#endif
#include <jpeglib.h>

unsigned image_values(void), enhanced_values(void), weight_values(void), workspace_values(void);
void sr_graph(const float *, const float *, float *, float *);

enum { halo = 9, max_side = 6000, max_pixels = 24000000 };

struct jpeg_error {
    struct jpeg_error_mgr manager;
    jmp_buf *escape;
};

struct job {
    struct jpeg_decompress_struct source;
    struct jpeg_compress_struct output;
    struct jpeg_error source_error, output_error;
    jmp_buf escape;
    FILE *input, *result;
    unsigned owns_output;
    uint8_t *row, *source_band, *output_band;
    float *weights, *in, *out, *arena;
};

static void jpeg_fail(j_common_ptr jpeg)
{
    struct jpeg_error *error = (struct jpeg_error *)jpeg->err;
    (*jpeg->err->output_message)(jpeg);
    longjmp(*error->escape, 1);
}

static void jpeg_message(j_common_ptr jpeg, int level)
{
    if (level < 0)
        jpeg_fail(jpeg);
}

static struct jpeg_error_mgr *jpeg_errors(struct jpeg_error *error, jmp_buf *escape)
{
    error->escape = escape;
    jpeg_std_error(&error->manager);
    error->manager.error_exit = jpeg_fail;
    error->manager.emit_message = jpeg_message;
    return &error->manager;
}

static unsigned exif_u16(const uint8_t *p, int little)
{
    return little ? p[0] | (unsigned)p[1] << 8 : p[1] | (unsigned)p[0] << 8;
}

static uint32_t exif_u32(const uint8_t *p, int little)
{
    return little ? exif_u16(p, 1) | (uint32_t)exif_u16(p + 2, 1) << 16
                  : exif_u16(p + 2, 0) | (uint32_t)exif_u16(p, 0) << 16;
}

static int upright(jpeg_saved_marker_ptr marker)
{
    for (; marker; marker = marker->next) {
        if (marker->data_length < 6 || memcmp(marker->data, "Exif\0\0", 6))
            continue;
        const uint8_t *tiff = marker->data + 6;
        unsigned size = marker->data_length - 6;
        if (size < 8 || (memcmp(tiff, "II", 2) && memcmp(tiff, "MM", 2)))
            return 0;
        int little = tiff[0] == 'I';
        uint32_t offset = exif_u32(tiff + 4, little);
        if (exif_u16(tiff + 2, little) != 42 || offset < 8 || offset > size - 2)
            return 0;
        unsigned count = exif_u16(tiff + offset, little);
        if (count > (size - offset - 2) / 12)
            return 0;
        const uint8_t *entry = tiff + offset + 2;
        for (unsigned i = 0; i < count; ++i, entry += 12) {
            if (exif_u16(entry, little) == 0x112 &&
                (exif_u16(entry + 2, little) != 3 || exif_u32(entry + 4, little) != 1 ||
                 exif_u16(entry + 8, little) != 1))
                return 0;
        }
    }
    return 1;
}

static int read_weights(struct job *job, const char *path)
{
    FILE *file = fopen(path, "rb");
    if (!file)
        return 0;
    unsigned count = weight_values();
    job->weights = malloc(count * sizeof(float));
    int ok = job->weights && fread(job->weights, sizeof(float), count, file) == count &&
             fgetc(file) == EOF && !ferror(file);
    fclose(file);
    return ok;
}

static int create_output(struct job *job, const char *path)
{
    int fd = open(path, O_CREAT | O_EXCL | O_WRONLY | file_binary, 0666);
    if (fd < 0) {
        perror(path);
        return 0;
    }
    job->owns_output = 1;
    job->result = fdopen(fd, "wb");
    if (!job->result) {
        close_file(fd);
        return 0;
    }
    return 1;
}

static void read_row(struct job *job)
{
    if (jpeg_read_scanlines(&job->source, &job->row, 1) != 1)
        jpeg_fail((j_common_ptr)&job->source);
}

static int enhance_tile(struct job *job, unsigned tile, unsigned band_pitch, unsigned y,
                        unsigned x, unsigned width, unsigned height, unsigned out_pitch)
{
    unsigned plane = tile * tile;
    unsigned side = tile * 2, out_plane = side * side;
    memset(job->in, 0, image_values() * sizeof(float));
    for (unsigned dy = 0; dy < height + 2*halo; ++dy) {
        const uint8_t *row = job->source_band + ((y + dy) % tile) * band_pitch + x * 3;
        for (unsigned dx = 0; dx < width + 2*halo; ++dx)
            for (unsigned c = 0; c < 3; ++c)
                job->in[c*plane + dy*tile + dx] = row[dx*3 + c] * (1.0f/255);
    }
    sr_graph(job->in, job->weights, job->out, job->arena);
    for (unsigned dy = 0; dy < height*2; ++dy) {
        uint8_t *row = job->output_band + dy*out_pitch + x*6;
        for (unsigned dx = 0; dx < width*2; ++dx) {
            for (unsigned c = 0; c < 3; ++c) {
                float value = job->out[c*out_plane + (dy+2*halo)*side + dx+2*halo];
                if (!isfinite(value))
                    return 0;
                row[dx*3+c] = (uint8_t)(value <= 0 ? 0 : value >= 1 ? 255 : value*255 + .5f);
            }
        }
    }
    return 1;
}

static int process(struct job *job, const char *src, const char *dst, const char *model)
{
    if (setjmp(job->escape))
        return 0;
    if (!read_weights(job, model)) {
        fprintf(stderr, "Cannot load the trained model\n");
        return 0;
    }
    job->input = fopen(src, "rb");
    if (!job->input) {
        perror(src);
        return 0;
    }
    job->source.err = jpeg_errors(&job->source_error, &job->escape);
    jpeg_create_decompress(&job->source);
    jpeg_stdio_src(&job->source, job->input);
    jpeg_save_markers(&job->source, JPEG_APP0 + 1, 65535);
    jpeg_read_header(&job->source, TRUE);
    unsigned width = job->source.image_width, height = job->source.image_height;
    if (width < 4*halo || height < 4*halo || width > max_side || height > max_side ||
        width * height > max_pixels || job->source.data_precision != 8 ||
        job->source.num_components != 3 || jpeg_has_multiple_scans(&job->source) ||
        !upright(job->source.marker_list)) {
        fprintf(stderr, "Expected an upright, single-scan RGB or YCbCr JPEG in the supported size range\n");
        return 0;
    }
    job->source.out_color_space = JCS_RGB;
    jpeg_start_decompress(&job->source);
    unsigned tile = 1;
    while (3*tile*tile < image_values())
        ++tile;
    if (tile <= 2*halo || 3*tile*tile != image_values() || enhanced_values() != 12*tile*tile)
        return 0;
    unsigned interior = tile - 2*halo;
    unsigned crop_w = width/2, crop_h = height/2;
    unsigned left = (width - crop_w)/2 - halo, top = (height - crop_h)/2 - halo;
    unsigned band_pitch = (crop_w + 2*halo)*3, out_pitch = crop_w*6;
    job->row = malloc(width*3);
    job->source_band = malloc(tile*band_pitch);
    job->output_band = malloc(2*interior*out_pitch);
    job->in = malloc(image_values() * sizeof(float));
    job->out = malloc(enhanced_values() * sizeof(float));
    job->arena = malloc(workspace_values() * sizeof(float));
    if (!job->row || !job->source_band || !job->output_band || !job->in || !job->out || !job->arena) {
        fprintf(stderr, "Cannot allocate crop buffers\n");
        return 0;
    }
    if (!create_output(job, dst))
        return 0;
    job->output.err = jpeg_errors(&job->output_error, &job->escape);
    jpeg_create_compress(&job->output);
    jpeg_stdio_dest(&job->output, job->result);
    job->output.image_width = 2*crop_w;
    job->output.image_height = 2*crop_h;
    job->output.input_components = 3;
    job->output.in_color_space = JCS_RGB;
    jpeg_set_defaults(&job->output);
    job->output.comp_info[0].v_samp_factor = 1; /* 4:2:2 */
    jpeg_set_quality(&job->output, 95, TRUE);
    jpeg_start_compress(&job->output, TRUE);
    if (jpeg_skip_scanlines(&job->source, top) != top)
        return 0;
    unsigned tiles = 0;
    for (unsigned y = 0; y < crop_h; y += interior) {
        unsigned h = crop_h-y < interior ? crop_h-y : interior;
        while (job->source.output_scanline < top+y+h+2*halo) {
            unsigned row = job->source.output_scanline - top;
            read_row(job);
            memcpy(job->source_band + (row%tile)*band_pitch, job->row + left*3, band_pitch);
        }
        for (unsigned x = 0; x < crop_w; x += interior) {
            unsigned w = crop_w-x < interior ? crop_w-x : interior;
            if (!enhance_tile(job, tile, band_pitch, y, x, w, h, out_pitch)) {
                fprintf(stderr, "Nonfinite model output\n");
                return 0;
            }
            ++tiles;
        }
        for (unsigned dy = 0; dy < 2*h; ++dy) {
            JSAMPROW line = job->output_band + dy*out_pitch;
            if (jpeg_write_scanlines(&job->output, &line, 1) != 1)
                return 0;
        }
    }
    while (job->source.output_scanline < height)
        read_row(job);
    jpeg_finish_decompress(&job->source);
    jpeg_finish_compress(&job->output);
    if (fflush(job->result) || sync_file(job->result))
        return 0;
    fprintf(stdout, "%u x %u -> %u x %u, %u tiles, %zu bytes of work buffers\n",
            crop_w, crop_h, 2*crop_w, 2*crop_h, tiles,
            (size_t)width*3 + tile*band_pitch + 2*interior*out_pitch +
            (image_values()+enhanced_values()+workspace_values()+weight_values())*sizeof(float));
    return 1;
}

int main(int argc, char **argv)
{
    if (argc != 4) {
        fprintf(stderr, "Usage: %s INPUT.JPG NEW_OUTPUT.JPG WEIGHTS.f32\n", argv[0]);
        return 2;
    }
    struct job *job = calloc(1, sizeof(*job));
    if (!job)
        return 1;
    int ok = process(job, argv[1], argv[2], argv[3]);
    jpeg_destroy_decompress(&job->source);
    jpeg_destroy_compress(&job->output);
    if (job->input)
        fclose(job->input);
    if (job->result && fclose(job->result))
        ok = 0;
    if (!ok && job->owns_output && remove(argv[2]))
        perror("Cannot remove incomplete output");
    free(job->row);
    free(job->source_band);
    free(job->output_band);
    free(job->weights);
    free(job->in);
    free(job->out);
    free(job->arena);
    free(job);
    return ok ? 0 : 1;
}
