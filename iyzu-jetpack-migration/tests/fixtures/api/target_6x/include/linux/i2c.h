struct i2c_client;
struct i2c_device_id;
const struct i2c_device_id *i2c_client_get_device_id(const struct i2c_client *client);
struct i2c_driver {
	unsigned int class;
	int (*probe)(struct i2c_client *client);
	void (*remove)(struct i2c_client *client);
	struct device_driver driver;
	const struct i2c_device_id *id_table;
};
int i2c_transfer(void *adap, void *msgs, int num);
