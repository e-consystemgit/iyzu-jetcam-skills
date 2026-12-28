/* synthetic tegracam-style driver written for the 5.x API; char literal '"' must not confuse the lexer */
#include <linux/module.h>
#include <linux/i2c.h>
#include <linux/gpio.h>
static char q = '"';
static void cam_gpio(unsigned gpio) { if (gpio_cansleep(gpio)) gpio_set_value(gpio, 1); }
static int cam_probe(struct i2c_client *client, const struct i2c_device_id *id)
{
	cam_gpio(1);
	tegracam_device_register(0);
	tegracam_v4l2subdev_register(0, 1);
#ifdef FEATURE_SYNC_ENABLED
	vendor_sync_init(0);
#endif
	return 0;
}
static int cam_remove(struct i2c_client *client) { return 0; }
static struct i2c_driver cam_i2c_driver = {
	.driver = { .name = "cam", .owner = 0, },
	.probe = cam_probe,
	.remove = cam_remove,
};
module_i2c_driver(cam_i2c_driver);
MODULE_LICENSE("GPL");
