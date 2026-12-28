/* synthetic direct-V4L2 YUV driver (MCU style), 5.x API */
#include <linux/module.h>
#include <linux/i2c.h>
#include <media/v4l2-subdev.h>
static int yuv_g_fi(void *sd, void *fi) { return 0; }
static int yuv_s_stream(void *sd, int en) { return 0; }
static const struct v4l2_subdev_video_ops yuv_video_ops = {
	.g_frame_interval = yuv_g_fi,
	.s_stream = yuv_s_stream,
};
static int yuv_probe(struct i2c_client *client, const struct i2c_device_id *id)
{
	v4l2_i2c_subdev_init(0, client, 0);
	return v4l2_async_register_subdev(0);
}
static int yuv_remove(struct i2c_client *client) { return 0; }
static struct i2c_driver yuv_driver = { .probe = yuv_probe, .remove = yuv_remove, };
module_i2c_driver(yuv_driver);
MODULE_LICENSE("GPL");
