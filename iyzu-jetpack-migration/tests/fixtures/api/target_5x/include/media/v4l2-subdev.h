struct v4l2_subdev_video_ops {
	int (*g_frame_interval)(void *sd, void *interval);
	int (*s_frame_interval)(void *sd, void *interval);
	int (*s_stream)(void *sd, int enable);
};
struct v4l2_subdev_pad_ops {
	int (*set_fmt)(void *sd, void *state, void *format);
};
void v4l2_i2c_subdev_init(void *sd, void *client, const void *ops);
int v4l2_async_register_subdev(void *sd);
