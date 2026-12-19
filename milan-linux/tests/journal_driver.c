// SPDX-License-Identifier: Apache-2.0
// model_update_import on one path, as milan-ctrld calls it before it opens its journal: its warnings on stdout,
// then import=<its return>
#include "model_update.h"
#include "nvm_klj2.h"
#include <stdint.h>
#include <stdio.h>
static void report(const char *s) { puts(s); }
uint32_t milan_nvm_entity_id_lo = 0xfe000002u, milan_nvm_entity_id_hi = 0x020000ffu;
uint32_t milan_nvm_model_id_lo = MILAN_NVM_SHAPE_MODEL_ID_LO, milan_nvm_model_id_hi = MILAN_NVM_SHAPE_MODEL_ID_HI;
int main(int argc, char **argv)
{
	if (argc != 2) return 2;
	const struct model_update_target target = {report};
	int rc = model_update_import(argv[1], NVM_MODEL_ID, &target);
	printf("import=%d\n", rc);
	return rc < 0 ? 1 : 0;
}
