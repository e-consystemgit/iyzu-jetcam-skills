int gpio_cansleep(unsigned gpio);
int gpiod_cansleep(const void *desc);
void *gpio_to_desc(unsigned gpio);
void gpio_set_value(unsigned gpio, int value);
